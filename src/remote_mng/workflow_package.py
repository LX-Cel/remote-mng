"""Read and write portable, bounded workflow packages without extracting archive paths."""
from __future__ import annotations

import base64
import binascii
from contextlib import ExitStack, contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import zipfile
import zlib

from .errors import RemoteError
from .workflow_definition import MAX_DEFINITION, encode_json, relative_file, validate_definition, validate_draft


MAX_SCRIPT = 128 * 1024
MAX_SCRIPTS = 512 * 1024
MAX_PACKAGE = 1024 * 1024


def _error(message):
    raise RemoteError("invalid_workflow_package", message)


def _pairs(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            _error("JSON 中存在重名字段。")
        obj[key] = value
    return obj


def parse_workflow_json(data):
    if len(data) > MAX_DEFINITION:
        _error("工作流 JSON 文件过大。")
    try:
        return json.loads(data.decode("utf-8-sig"), object_pairs_hook=_pairs)
    except (ValueError, RecursionError):
        _error("工作流文件不是有效的 UTF-8 JSON。")


def parse_definition_json(data, *, draft=False):
    """Use the same bounded, duplicate-key-aware parser for saving and importing."""
    doc = parse_workflow_json(data)
    if not draft:
        return validate_definition(doc)
    validate_draft(doc)
    return doc  # Preserve omission until the manager assigns the final title.


def script_workspace(definition, filename, fallback=None, *, bindings=None):
    """Infer one project's role for a dependency from the steps that actually use it."""
    projects = {r["key"] for r in definition["roles"] if r["kind"] == "workspace"}
    if fallback is not None and (not isinstance(fallback, str) or fallback not in projects):
        raise RemoteError("workflow_workspace_required", "请选择工作流中有效的项目目录。")
    sources = set()
    for step in definition["steps"]:
        if step.get("script") == filename:
            role = step["role"] if step["kind"] == "local" else step.get("workspace")
            if role:
                sources.add(role)
        elif step["kind"] == "transfer" and "workspace" in step and step.get("source") == filename:
            sources.add(step["workspace"])
    if len(sources) == 1:
        return sources.pop()
    if len(sources) > 1:
        _error(f"{filename} 在多个项目中同名。请为不同的脚本使用不同的项目相对路径。")
    if fallback is not None:
        return fallback
    if len(projects) == 1:
        return projects.pop()
    # Unreferenced support files (such as a module imported by a script) have
    # no step role. Only compare this exact path in the user's bound projects.
    relative_file(filename)
    matched = {}
    for role in sorted(projects.intersection(bindings or {})):
        root = workspace_path(bindings[role])
        if root not in matched and _contains_script(root, filename):
            matched[root] = role
    if len(matched) == 1:
        return next(iter(matched.values()))
    if matched:
        raise RemoteError("workflow_workspace_required", f"多个已绑定项目中都有 {filename}。请明确指定项目目录或附带脚本。")
    raise RemoteError("workflow_workspace_required", f"所有已绑定的项目目录都未找到 {filename}。请准备文件或附带脚本。")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def _script_text(data):
    if len(data) > MAX_SCRIPT or b"\0" in data:
        _error("附带脚本必须是 128 KiB 以内的 UTF-8 文本。")
    try:
        return data.decode("utf-8")
    except UnicodeError:
        _error("附带脚本必须是 UTF-8 文本。")


def _plain(info):
    return not (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400)


def _contains_script(root, relative):
    file = root.joinpath(*relative.split("/"))
    try:
        current = root
        for part in relative.split("/"):
            current = current / part
            try:
                info = current.lstat()
            except FileNotFoundError:
                return False
            if not _plain(info) or (current != file and not stat.S_ISDIR(info.st_mode)):
                _error(f"无法安全核对 {relative}：请检查所绑定项目中的链接或目录。")
        # Also verify readability, link count and handle identity. An
        # inaccessible candidate must not silently give another project priority.
        with open_project_file(file):
            return True
    except OSError as exc:
        raise RemoteError("invalid_workflow_package", f"无法核对项目文件 {relative} 的访问权限。") from exc


def workspace_path(value):
    if not isinstance(value, str) or "\0" in value or len(value) > 4096:
        _error("请选择本机项目目录的绝对路径。")
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        _error("项目目录必须是绝对路径。")
    try:
        for parent in (*reversed(path.parents), path):
            info = parent.lstat()
            if not stat.S_ISDIR(info.st_mode) or not _plain(info):
                _error("项目目录不能经过符号链接或重解析点。")
        return path
    except OSError:
        _error("无法访问绑定的项目目录。")


def bound_workspace(role, value):
    try:
        return workspace_path(value)
    except RemoteError as exc:
        path = value if isinstance(value, str) and len(value) <= 4096 else ""
        raise RemoteError(exc.code, f"项目「{role['label']}」{exc.message}" + (f" 位置：{path}" if path else ""),
                          {**exc.details, "field": "workspace", "role": role["key"], "path": path,
                           "business_input": "not_sent"}) from exc


def _windows_handle_path(fd):
    import ctypes
    from ctypes import wintypes
    import msvcrt

    get_path = ctypes.WinDLL("kernel32", use_last_error=True).GetFinalPathNameByHandleW
    get_path.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    get_path.restype = wintypes.DWORD
    buffer = ctypes.create_unicode_buffer(32768)
    length = get_path(msvcrt.get_osfhandle(fd), buffer, len(buffer), 0)
    if not 0 < length < len(buffer):
        _error("无法确认项目脚本实际位置。")
    # DOS and network volume names use different extended path prefixes.
    name = buffer.value
    if name.startswith("\\\\?\\UNC\\"):
        return Path("\\\\" + name[8:])
    return Path(name.removeprefix("\\\\?\\"))


@contextmanager
def open_project_file(file, *, portable=True):
    """Open a regular file without following links; verify its identity through consumption."""
    file = Path(file)
    workspace_path(str(file.parent))
    if portable:
        relative_file(file.name)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NONBLOCK", 0)
    try:
        before = file.lstat()
        if not (stat.S_ISREG(before.st_mode) and _plain(before) and before.st_nlink == 1):
            _error("所选文件必须是项目目录内的普通文件。")
        with ExitStack() as stack:
            if os.name == "posix":
                dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                directory = os.open(file.anchor, dir_flags)
                stack.callback(os.close, directory)
                for part in file.parts[1:-1]:
                    directory = os.open(part, dir_flags, dir_fd=directory)
                    stack.callback(os.close, directory)
                fd = os.open(file.name, flags, dir_fd=directory)
            else:
                fd = os.open(file, flags)
            stream = stack.enter_context(os.fdopen(fd, "rb"))
            if os.name == "nt" and _windows_handle_path(fd) != file:
                _error("打开的文件与选定的项目文件不一致。")
            opened = os.fstat(fd)
            if (not os.path.samestat(before, opened) or not stat.S_ISREG(opened.st_mode)
                    or opened.st_nlink != 1):
                _error("打开前文件已改变，请重新选择。")
            yield stream
            end = os.fstat(fd)
            if (not os.path.samestat(end, file.lstat()) or end.st_size != opened.st_size
                    or end.st_mtime_ns != opened.st_mtime_ns or end.st_ctime_ns != opened.st_ctime_ns
                    or end.st_nlink != 1):
                _error("文件在读取期间发生变化，请重试。")
    except OSError as exc:
        raise RemoteError("invalid_workflow_package", f"无法读取所选的项目文件：{file.name}") from exc


def read_project_script(workspace, relative):
    """Open only the inspected regular file, without following a project link."""
    root = Path(workspace)
    relative_file(relative)
    file = root.joinpath(*relative.split("/"))
    with open_project_file(file) as handle:
        if os.fstat(handle.fileno()).st_size > MAX_SCRIPT:
            _error("单个脚本不能超过 128 KiB。")
        return _script_text(handle.read(MAX_SCRIPT + 1))


def script_info(path, data):
    return {"path": path, "size": len(data), "sha256": sha256(data)}


def package_bytes(definition, scripts):
    definition_bytes = encode_json(validate_definition(definition))
    if not scripts:
        return definition_bytes
    raw = {p: c.encode("utf-8") for p, c in scripts.items()}
    if not raw.keys() <= set(definition["requires"]) or sum(map(len, raw.values())) > MAX_SCRIPTS:
        _error("脚本选择超出声明范围或总计超过 512 KiB。")
    files = []
    for name, data in raw.items():
        _script_text(data)
        files.append(script_info(name, data))
    manifest = {"format": "remote-mng.workflow-package", "version": 1,
                "definition_sha256": sha256(definition_bytes), "scripts": files}
    output = io.BytesIO()
    # Stored entries allow inspection with normal ZIP tools and predictable size limits.
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr("workflow.json", definition_bytes)
        archive.writestr("manifest.json", encode_json(manifest))
        for name, data in raw.items():
            archive.writestr("scripts/" + name, data)
    result = output.getvalue()
    if len(result) > MAX_PACKAGE:
        _error("分享包不能超过 1 MiB。")
    return result


def _unpack(archive):
    entries = archive.infolist()
    if not 2 <= len(entries) <= 50:
        _error("分享包的文件数量无效。")
    names = set()
    total = 0
    for entry in entries:
        name = entry.filename
        mode = entry.external_attr >> 16
        if (name in names or name != entry.orig_filename or entry.flag_bits & 1 or entry.is_dir()
                or stat.S_IFMT(mode) not in (0, stat.S_IFREG)
                or entry.compress_type not in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED)):
            _error("分享包含有重复、加密或非普通文件。")
        names.add(name)
        if name in ("workflow.json", "manifest.json"):
            if entry.file_size > MAX_DEFINITION:
                _error("分享包元数据过大。")
        else:
            if not name.startswith("scripts/") or entry.file_size > MAX_SCRIPT:
                _error("分享包包含未声明的条目或脚本过大。")
            relative_file(name.removeprefix("scripts/"))
            total += entry.file_size
    if total > MAX_SCRIPTS or not {"workflow.json", "manifest.json"} <= names:
        _error("分享包不完整或脚本总计超过 512 KiB。")
    definition_bytes = archive.read("workflow.json")
    definition = parse_definition_json(definition_bytes)
    manifest = parse_workflow_json(archive.read("manifest.json"))
    if (not isinstance(manifest, dict) or set(manifest) != {"format", "version", "definition_sha256", "scripts"}
            or manifest["format"] != "remote-mng.workflow-package" or type(manifest["version"]) is not int
            or manifest["version"] != 1 or manifest["definition_sha256"] != sha256(definition_bytes)
            or not isinstance(manifest["scripts"], list) or len(manifest["scripts"]) > 48):
        _error("分享包清单或工作流摘要无效。")
    scripts = {}
    for item in manifest["scripts"]:
        if not isinstance(item, dict) or set(item) != {"path", "size", "sha256"}:
            _error("分享包的脚本清单无效。")
        name = relative_file(item["path"])
        if (name not in definition["requires"] or name in scripts or "scripts/" + name not in names
                or type(item["size"]) is not int):
            _error("分享包中的脚本未声明、缺失或重复。")
        data = archive.read("scripts/" + name)
        if script_info(name, data) != item:
            _error("脚本大小或 SHA-256 摘要不匹配。")
        scripts[name] = _script_text(data)
    if len(scripts) + 2 != len(names):
        _error("分享包包含清单之外的条目。")
    return definition, scripts


def decode_package(content_b64):
    if not isinstance(content_b64, str) or len(content_b64) > 4 * ((MAX_PACKAGE + 2) // 3):
        _error("分享文件不能超过 1 MiB。")
    try:
        raw = base64.b64decode(content_b64, validate=True)
    except (binascii.Error, ValueError):
        _error("无法解码分享文件。")
    if len(raw) > MAX_PACKAGE:
        _error("分享文件不能超过 1 MiB。")
    if raw.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                definition, scripts = _unpack(archive)
        except (zipfile.BadZipFile, NotImplementedError, RuntimeError, ValueError, OSError, EOFError, zlib.error):
            _error("无法打开或校验工作流 ZIP 文件。")
    else:
        definition, scripts = parse_definition_json(raw), {}
    return definition, scripts, sha256(raw)

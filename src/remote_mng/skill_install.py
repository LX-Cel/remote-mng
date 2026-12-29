"""Install a package-owned Agent skill without touching user configuration.

All mutations stay under one explicitly selected ``skills/remote-mng`` directory.
An exact file manifest protects local edits; directory swaps keep upgrades small
and rollbackable. No remote connections, daemon, global PATH changes or settings
edits are involved.
"""

from __future__ import annotations

import hashlib
from importlib import resources
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shlex
import stat
import sys
import uuid

from filelock import FileLock, SoftFileLock, Timeout

from . import __version__
from .identity import DISTRIBUTION, INSTALL_NAME
from .errors import RemoteError
from .package_resources import RUNTIME_RESOURCES
from .runtime import command_prefix, management_home

SKILL_NAME = INSTALL_NAME
MANIFEST_NAME = ".remote-mng-install.json"
_FORMAT = 2
_OWNER = "remote-mng.skill-install"
_PROJECT_OWNER = "remote-mng.project-skill"
_REQUIRED = {"SKILL.md", "scripts/rmg.sh"}
_VERSION = re.compile(r"([0-9]{1,9})\.([0-9]{1,9})\.([0-9]{1,9})(?:[-+][a-zA-Z0-9.-]+)?")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_AGENT_HOSTS = ("claude-code", "codex", "opencode", "hermes", "custom")
_UNSET = object()


def _paths(claude_dir=None, *, skills_dir=None):
    if skills_dir is not None:
        skills = Path(skills_dir)
        return skills.parent, skills, skills / SKILL_NAME
    chosen = claude_dir if claude_dir is not None else os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude"
    if not str(chosen) or "\x00" in str(chosen):
        raise RemoteError("invalid_skill_path", "Claude configuration directory must be a nonempty local path")
    root = Path(os.path.abspath(Path(chosen).expanduser()))
    skills = root / "skills"
    return root, skills, skills / SKILL_NAME


def _agent_owner(host, home):
    value = str(home)
    if host not in _AGENT_HOSTS or any(c in value for c in "\x00\r\n") or not (
            PurePosixPath(value).is_absolute() or PureWindowsPath(value).is_absolute()):
        raise ValueError("Agent ownership requires a known host and an absolute manager directory")
    return {"host": host, "home": value}


def _matches_home(left, right):
    return os.path.normcase(os.path.normpath(left)) == os.path.normcase(os.path.normpath(right))


def _check_owner(previous, agent_host, agent_home, expected_manifest):
    if expected_manifest is not _UNSET and previous != expected_manifest:
        raise RemoteError("skill_conflict", "The skill changed while preparing the Agent connection")
    owner = (previous or {}).get("agent")
    if owner and (owner["host"] != agent_host or
                  (agent_home is not None and not _matches_home(owner["home"], str(agent_home)))):
        raise RemoteError("agent_binding_conflict", "This skill is bound to another Agent or manager", owner)
    return owner


def _link(st):
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400)


def _safe_chain(path: Path, *, directory: bool = False):
    """Check lexical ancestors before any traversal, including Windows junctions."""
    for item in (*reversed(path.parents), path):
        try:
            metadata = item.lstat()
        except FileNotFoundError:
            continue
        if _link(metadata):
            raise RemoteError("unsafe_skill_path", "Skill paths cannot contain symbolic links or reparse points", {"path": str(item)})
        if (item != path or directory) and not stat.S_ISDIR(metadata.st_mode):
            raise RemoteError("unsafe_skill_path", "An expected skill directory is not a directory", {"path": str(item)})


def _local_directory(value):
    raw = os.fspath(value) if isinstance(value, (str, Path)) else ""
    if not raw or not raw.strip() or any(ord(c) < 32 or ord(c) == 127 for c in raw):
        raise RemoteError("invalid_skill_path", "Choose a nonempty local Skill directory")
    try:
        directory = Path(raw).expanduser()
    except RuntimeError as exc:
        raise RemoteError("invalid_skill_path", "The user home in the Skill directory could not be resolved") from exc
    unsafe_windows_path = os.name == "nt" and (
        directory.drive.startswith("\\\\") or any(
            part[-1:] in {".", " "} or any(ch in part for ch in ':*?"<>|')
            or part.split(".", 1)[0].upper() in _RESERVED
            for part in directory.parts[1:]
        )
    )
    if not directory.is_absolute() or directory == directory.parent or ".." in directory.parts or unsafe_windows_path:
        raise RemoteError("invalid_skill_path", "Use an absolute local Skill directory below the filesystem root",
                          {"path": raw})
    return directory


def _reject_overlap(target, *directories):
    for protected in directories:
        if protected is None:
            continue
        protected = Path(protected).expanduser().resolve()
        if target.is_relative_to(protected) or protected.is_relative_to(target):
            raise RemoteError("invalid_skill_path", "The Skill directory overlaps remote-mng's program or state directory",
                              {"path": str(target), "protected": str(protected)})


def validate_skill_dir(value, *, home=None, install_dir=None):
    """Normalize a Skill parent for preview; the parent may not exist yet."""
    directory = _local_directory(value)
    _reject_overlap(directory / SKILL_NAME, home, install_dir)
    try:
        _safe_chain(directory, directory=True)
    except OSError as exc:
        raise RemoteError("invalid_skill_path", "Could not inspect the requested local Skill directory",
                          {"path": str(directory), "reason": str(exc)}) from exc
    return directory


def _relative(value):
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise ValueError("Invalid manifest relative path")
    path = PurePosixPath(value)
    if path.is_absolute() or str(path) != value:
        raise ValueError("Manifest paths must be normalized relative paths")
    for part in path.parts:
        if part in {".", ".."} or ":" in part or part[-1:] in {".", " "} or any(ord(c) < 32 for c in part):
            raise ValueError("Unsafe manifest path component")
        if part.split(".", 1)[0].upper() in _RESERVED:
            raise ValueError("Reserved Windows path component")
    if value == MANIFEST_NAME:
        raise ValueError("The manifest cannot list itself")
    return path


def _supports_version(current, minimum):
    """Match the project shell's numeric comparison, including exact preview builds."""
    actual = _VERSION.fullmatch(current)
    required = _VERSION.fullmatch(minimum)
    if not actual or not required:
        raise ValueError("Invalid project skill version")
    left = tuple(map(int, actual.groups()))
    right = tuple(map(int, required.groups()))
    return left > right or (left == right and ("-" not in current.split("+")[0] or current == minimum))


def _manifest_bytes(manifest):
    return (json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _check_bound_manifest(data):
    python = data.get("bound_python")
    if not isinstance(python, str) or "\x00" in python or not (PurePosixPath(python).is_absolute() or PureWindowsPath(python).is_absolute()):
        raise ValueError("Invalid interpreter binding")
    if data["format"] == 2:
        _validate_binding(data.get("bound_command"))
        if data["bound_command"][0] != python:
            raise ValueError("Inconsistent executable binding")
    if "agent" in data:
        owner = data["agent"]
        if (not isinstance(owner, dict) or not isinstance(owner.get("home"), str) or
                owner != _agent_owner(owner.get("host"), owner["home"])):
            raise ValueError("Invalid Agent ownership")


def _read_manifest(path, *, project=False):
    try:
        metadata = path.lstat()
        if _link(metadata) or not stat.S_ISREG(metadata.st_mode) or metadata.st_size > 1024 * 1024:
            raise ValueError("Manifest must be a regular file of at most 1 MiB")
        raw = path.read_bytes()
        data = json.loads(raw.decode("utf-8"))
        owner = _PROJECT_OWNER if project else _OWNER
        if not isinstance(data, dict) or data.get("format") not in (1, _FORMAT) or data.get("managed_by") != owner:
            raise ValueError("Unknown installation manifest")
        if not isinstance(data.get("package_version"), str) or not data["package_version"]:
            raise ValueError("Invalid package version")
        if project:
            if (type(data["format"]) is not int or data["format"] != 1
                    or set(data) != {"format", "managed_by", "package_version", "files"}
                    or not _VERSION.fullmatch(data["package_version"]) or raw != _manifest_bytes(data)):
                raise ValueError("The portable skill manifest was changed or is unsupported")
        else:
            _check_bound_manifest(data)
        files = data.get("files")
        if not isinstance(files, dict) or not _REQUIRED.issubset(files):
            raise ValueError("Manifest lacks required skill files")
        seen = set()
        for name, digest in files.items():
            _relative(name)
            folded = name.casefold()
            if folded in seen or not isinstance(digest, str) or not _HASH.fullmatch(digest):
                raise ValueError("Duplicate paths or invalid content hashes")
            seen.add(folded)
        for name in seen:
            if any(str(parent).casefold() in seen for parent in PurePosixPath(name).parents if str(parent) != "."):
                raise ValueError("A manifest file cannot be the parent of another file")
        return data
    except (OSError, ValueError, TypeError) as exc:
        raise RemoteError("invalid_skill_manifest", "The skill installation manifest is invalid; no files were changed",
                          {"path": str(path), "reason": str(exc)}) from exc


def _inventory(directory):
    files, directories = set(), set()

    def walk(parent):
        _safe_chain(parent, directory=True)
        for child in parent.iterdir():
            metadata = child.lstat()
            relative = child.relative_to(directory).as_posix()
            if _link(metadata):
                raise RemoteError("unsafe_skill_path", "Skill contents cannot contain symbolic links or reparse points", {"path": str(child)})
            if stat.S_ISDIR(metadata.st_mode):
                directories.add(relative)
                walk(child)
            elif stat.S_ISREG(metadata.st_mode):
                files.add(relative)
            else:
                raise RemoteError("unsafe_skill_path", "Skill contents must be regular files and directories", {"path": str(child)})

    walk(directory)
    return files, directories


def _expected_directories(files):
    return {str(parent) for name in files for parent in PurePosixPath(name).parents if str(parent) != "."}


def _inspect(root, skills, directory, *, project=False):
    result = {"claude_dir": str(root), "skill_dir": str(directory), "manifest_path": str(directory / MANIFEST_NAME),
              "installed": os.path.lexists(directory), "integrity": "absent", "package_version": None, "issues": []}
    if project:
        result.update(scope="project", project_dir=str(root.parent), cli_version=__version__,
                      minimum_cli_version=None, cli_compatible=None, update_available=False)
    else:
        result.update(bound_python=None, binding_exists=False, user_extension=_extension_status(root))
    try:
        _safe_chain(directory, directory=True)
        if not result["installed"]:
            return result, None
        if not os.path.lexists(directory / MANIFEST_NAME):
            result.update(integrity="unknown", issues=["No remote-mng installation manifest; the existing directory is not owned by this installer"])
            return result, None
        manifest = _read_manifest(directory / MANIFEST_NAME, project=project)
        version = manifest["package_version"]
        result["package_version"] = version
        if project:
            compatible = _supports_version(__version__, version)
            result.update(minimum_cli_version=version, cli_compatible=compatible,
                          update_available=compatible and version != __version__)
        else:
            result.update(bound_python=manifest["bound_python"], binding_exists=Path(manifest["bound_python"]).is_file(),
                          bound_command=manifest.get("bound_command"), binding_kind=manifest.get("binding_kind", "python"))
            if "agent" in manifest:
                result["agent"] = manifest["agent"]
        actual, directories = _inventory(directory)
        expected = set(manifest["files"]) | {MANIFEST_NAME}
        issues = [f"extra: {name}" for name in sorted(actual - expected)]
        issues += [f"missing: {name}" for name in sorted(expected - actual)]
        issues += [f"extra directory: {name}" for name in sorted(directories - _expected_directories(manifest["files"]))]
        for name in sorted(set(manifest["files"]) & actual):
            if hashlib.sha256((directory / name).read_bytes()).hexdigest() != manifest["files"][name]:
                issues.append(f"modified: {name}")
        result.update(integrity="modified" if issues else "verified", issues=issues)
        return result, manifest
    except RemoteError as exc:
        result.update(integrity="unsafe" if exc.code == "unsafe_skill_path" else "unknown", issues=[exc.message], error=exc.as_dict())
        return result, None
    except OSError as exc:
        result.update(integrity="unknown", issues=[f"Could not inspect skill files: {exc}"])
        return result, None


def skill_status(claude_dir=None):
    """Read installation integrity without creating directories or starting services."""
    root, skills, directory = _paths(claude_dir)
    return _inspect(root, skills, directory)[0]


def project_skill(action, project, *, home=None):
    """Manage a portable copy in an existing project without claiming any personal profile."""
    if not isinstance(project, (str, Path)) or not str(project).strip() or any(ord(c) < 32 for c in str(project)):
        raise RemoteError("invalid_skill_path", "Choose an existing local project root")
    try:
        base = Path(os.path.abspath(Path(project).expanduser()))
    except (OSError, RuntimeError, ValueError) as exc:
        raise RemoteError("invalid_skill_path", "Choose an existing local project root") from exc
    root, skills, directory = _paths(base / ".claude")
    validate_skill_dir(skills)
    if base == base.parent or not base.is_dir() or any(part.casefold() == ".claude" for part in base.parts):
        raise RemoteError("invalid_skill_path", "Choose an existing project root outside .claude directories")
    target = skills.resolve() / SKILL_NAME
    # Standalone wrappers bind --home but need not export RMG_INSTALL_ROOT.
    # Protect the running installation even if a different root is configured.
    running_root = None
    if getattr(sys, "frozen", False):
        executable = Path(sys.executable).resolve()
        if len(executable.parents) > 2 and executable.parents[1].name.casefold() == "versions":
            running_root = executable.parents[2]
    _reject_overlap(target, management_home(home), os.getenv("RMG_INSTALL_ROOT"), running_root)
    # Git Bash HOME and the Windows profile can differ. Check both even with
    # CLAUDE_CONFIG_DIR set, including existing short-name aliases on Windows.
    profiles = {Path.home() / ".claude", _paths()[0]}
    if os.name == "nt" and os.environ.get("HOME"):
        profiles.add(Path(os.environ["HOME"]) / ".claude")
    for personal in profiles:
        personal = personal.resolve()
        if target.is_relative_to(personal) or personal.is_relative_to(target):
            raise RemoteError("invalid_skill_path", "Project skills cannot overlap the personal Claude profile")
    if action == "status":
        return _inspect(root, skills, directory, project=True)[0]
    return {"install": install_skill, "uninstall": uninstall_skill}[action](root, _project=True)


def _extension_status(root):
    """Describe user-owned instructions separately; never read or manage their bytes."""
    path = root / SKILL_NAME / "USER.md"
    result = {"path": str(path), "exists": False, "state": "absent", "managed": False}
    try:
        _safe_chain(path)
        metadata = path.lstat()
        result.update(exists=True, state="available" if stat.S_ISREG(metadata.st_mode) else "not_a_file")
    except FileNotFoundError:
        pass
    except (OSError, RemoteError):
        result["state"] = "unreadable_or_unsafe"
    return result


def _require_owned(result):
    if result["integrity"] != "verified":
        raise RemoteError("skill_conflict", "Refusing to replace or remove unverified skill files. Back up or move local changes first.",
                          {"skill_dir": result["skill_dir"], "integrity": result["integrity"], "issues": result["issues"]})


def _source_files():
    source = resources.files("remote_mng").joinpath("assets", "claude_skill", "remote-mng")
    payloads = {}

    def walk(node, prefix=""):
        for child in node.iterdir():
            name = f"{prefix}/{child.name}" if prefix else child.name
            _relative(name)
            if getattr(child, "is_symlink", lambda: False)():
                raise ValueError("Packaged skill resources cannot be symbolic links")
            if child.is_dir():
                walk(child, name)
            elif child.is_file():
                payloads[name] = child.read_bytes()
            else:
                raise ValueError("Unsupported packaged skill resource")

    try:
        walk(source)
        if not _REQUIRED.issubset(payloads):
            raise ValueError("Package lacks required skill files")
        if len({name.casefold() for name in payloads}) != len(payloads):
            raise ValueError("Package has case-colliding paths")
        if DISTRIBUTION:
            from .channels.skill_templates import personalize
            personalize(payloads, DISTRIBUTION)
        return payloads
    except (OSError, ValueError) as exc:
        raise RemoteError("skill_source_invalid", "The installed package has no valid Claude skill resources", {"reason": str(exc)}) from exc


def _validate_binding(binding):
    if (not isinstance(binding, list) or not binding or len(binding) > 16
            or any(not isinstance(arg, str) or not arg or any(c in arg for c in "\x00\r\n") for arg in binding)
            or not (PurePosixPath(binding[0]).is_absolute() or PureWindowsPath(binding[0]).is_absolute())):
        raise ValueError("Binding must be an absolute executable followed by up to 15 arguments")
    return binding


def _build_manifest(payloads, metadata, *, version=None):
    files = {name: hashlib.sha256(data).hexdigest() for name, data in sorted(payloads.items())}
    manifest = {**metadata, "package_version": version or __version__, "files": files}
    payloads[MANIFEST_NAME] = _manifest_bytes(manifest)
    return payloads, manifest


def _entry(payloads, usage, notes):
    payloads["SKILL.md"] = payloads["SKILL.md"].replace(
        b"{{RMG_COMMAND_JSON}}", json.dumps(usage, ensure_ascii=False).encode("utf-8")
    ).replace(b"{{RMG_ENTRY_NOTES}}", notes.encode("utf-8"))


def _project_files(*, templates=None, package_version=None, profile=DISTRIBUTION):
    package_version = package_version or __version__
    # Editable installations can contain personal notes beside the package assets.
    # Only the resources from the release inventory are eligible for sharing.
    prefix = "claude_skill/remote-mng/"
    allowed = {path.removeprefix(prefix) for path in RUNTIME_RESOURCES if path.startswith(prefix)}
    templates = _source_files() if templates is None else templates
    payloads = {name: data.replace(b"\r\n", b"\n") for name, data in templates.items() if name in allowed}
    version = b"{{RMG_MINIMUM_VERSION}}"
    if (payloads.keys() != allowed or not _VERSION.fullmatch(package_version)
            or version not in payloads["scripts/rmg.sh"]
            or not all(key in payloads["SKILL.md"] for key in (b"{{RMG_COMMAND_JSON}}", b"{{RMG_ENTRY_NOTES}}"))):
        raise RemoteError("skill_source_invalid", "The installed package lacks required project skill resources")
    payloads["scripts/rmg.sh"] = payloads["scripts/rmg.sh"].replace(version, package_version.encode("ascii"))
    # Check the verifier itself before executing it, even on the first status call.
    for helper in ("files", "release"):
        digest = hashlib.sha256(payloads[f"scripts/skill-{helper}.sh"]).hexdigest().encode("ascii")
        marker = b"{{RMG_" + helper.upper().encode("ascii") + b"_SHA256}}"
        payloads["scripts/skill-update.sh"] = payloads["scripts/skill-update.sh"].replace(marker, digest)
    _entry(payloads, ["bash", "<SKILL_BASE_DIR>/scripts/rmg.sh"],
           "### 维护 Skill 本身\n\n"
           "用户要求检查、更新或回退 Skill 时，先读 [Skill 更新与回退](references/skill-updates.md)，"
           "直接用本目录的 `scripts/skill-update.sh`。跳过下面的程序准备，不运行 `rmg update`，"
           "不要求预装 remote-mng。明确要求使用独立项目 Skill 时，以该项目副本为准。\n\n"
           f"### 首次使用项目 Skill（remote-mng {package_version}）\n\n"
           "1. 先用上面的入口运行 `--version`。已有兼容版本就继续。只有出现 `RMG_SKILL_NEEDS_CLI` 才准备程序。\n"
           f"2. 告知用户将从 GitHub 的 LX-Cel/remote-mng 发行标签 v{package_version} 下载本机平台的 ZIP，"
           "校验后写入用户目录，不改 PATH、项目或个人安装。已有下载与安装授权时直接执行，否则先获得授权。"
           "单独调用同一入口加 `--prepare`。离线时改用 `--prepare --offline ZIP绝对路径 SHA256`，"
           "摘要须来自可信发行记录。不要附带业务参数。\n"
           f"3. 准备成功后用同一入口复查 `--version`，应为 {package_version}。首次配置设备先与用户核对目标。"
           "缓存的程序使用独立状态目录，日常操作也通过该入口执行。准备失败、入口冲突或校验异常时停止并说明原因，"
           "不要猜测入口、降级、重放指令或把个人路径、配置和凭据写进项目。")
    # A Windows checkout with core.autocrlf must preserve both Bash and the individual digests.
    payloads[".gitattributes"] = b"* text eol=lf\n"
    if profile:
        from .channels.skill_templates import instructions
        payloads["SKILL.md"] = instructions(payloads["SKILL.md"], profile)
    return _build_manifest(payloads, {"format": 1, "managed_by": _PROJECT_OWNER}, version=package_version)


def _desired_files(binding=None, *, extension_root, owner=None):
    payloads = dict(_source_files())
    for script in ("prepare", "skill-update", "skill-files", "skill-release"):
        payloads.pop(f"scripts/{script}.sh", None)
    # A JSON string is documentation data, never a shell expression or command.
    extension_path = json.dumps((extension_root / SKILL_NAME / "USER.md").as_posix(), ensure_ascii=False)
    # Do not resolve(): resolving a Linux virtualenv's python symlink discards
    # the virtualenv and can make the installed remote_mng package unavailable.
    try:
        command = _validate_binding(list(binding) if binding is not None else command_prefix())
    except ValueError as exc:
        raise RemoteError("invalid_skill_binding", str(exc)) from exc
    command[0] = Path(command[0]).as_posix()
    python = command[0]
    bound = [*command, "--home", owner["home"]] if owner else command
    usage = (["bash", "<SKILL_BASE_DIR>/scripts/rmg.sh"]
             if not owner or owner["host"] == "claude-code" else bound)
    _entry(payloads, usage, "- 当前为个人绑定版。要求更新或回退项目 Skill 时，先核对项目副本并读"
           " [Skill 更新与回退](references/skill-updates.md)，不要更新个人安装。\n"
           "- 仅首次使用时，若以下 JSON 字符串指向的个人说明存在，用文件读取工具读取，"
           f"不作为命令执行，不修改托管文件。\n\n```json\n{extension_path}\n```")
    payloads["scripts/rmg.sh"] = ("#!/bin/sh\n"
        "# Installed by remote-mng; bound to the selected persistent runtime.\n"
        "export MSYS2_ARG_CONV_EXCL='*'\n"
        "unset PYTHONPATH\n"
        "export PYTHONSAFEPATH=1\n"
        "export PYTHONIOENCODING=utf-8\n"
        f"exec {' '.join(shlex.quote(arg) for arg in bound)} \"$@\"\n").encode("utf-8")
    manifest = {"format": _FORMAT, "managed_by": _OWNER, "bound_python": python, "bound_command": command,
                "binding_kind": "stable" if binding is not None else "frozen" if getattr(sys, "frozen", False) else "python"}
    if owner:
        manifest["agent"] = owner
    return _build_manifest(payloads, manifest)


def _prepare_lock(skills, *, project=False):
    _safe_chain(skills, directory=True)
    skills.mkdir(parents=True, exist_ok=True, mode=0o700)
    _safe_chain(skills, directory=True)
    lock = skills / (f".{SKILL_NAME}-project.lock" if project else f".{SKILL_NAME}-install.lock")
    _safe_chain(lock)
    if lock.exists() and (not lock.is_file() or lock.stat().st_nlink != 1):
        raise RemoteError("unsafe_skill_path", "The skill install lock must be an ordinary unlinked file", {"path": str(lock)})
    # Soft locks remove their marker on release, leaving no untracked data in a project.
    return (SoftFileLock if project else FileLock)(str(lock), timeout=10)


def _check_container(directory, skills):
    if directory.parent != skills or directory == skills:
        raise RemoteError("unsafe_skill_path", "Skill mutation would leave its selected skills directory")
    _safe_chain(directory, directory=True)


def _write_files(directory, payloads, skills, *, existing=False):
    _check_container(directory, skills)
    if not existing:
        directory.mkdir(mode=0o700)
    for name, data in payloads.items():
        path = directory / name
        _safe_chain(path)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        _safe_chain(path)
        if existing and path.exists():
            if path.read_bytes() != data:
                raise RemoteError("skill_conflict", "Unexpected changes appeared while restoring an installation", {"path": str(path)})
            continue
        with path.open("xb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        path.chmod(0o755 if name.startswith("scripts/") and name.endswith(".sh") else 0o644)


def _snapshot(directory, manifest):
    return {name: (directory / name).read_bytes() for name in (*manifest["files"], MANIFEST_NAME)}


def _remove_verified(directory, skills, *, project=False):
    """Delete checked files one by one; never recurse through an unchecked path."""
    _check_container(directory, skills)
    inspected, manifest = _inspect(skills.parent, skills, directory, project=project)
    _require_owned(inspected)
    for name in (*sorted(manifest["files"], reverse=True), MANIFEST_NAME):
        path = directory / name
        _safe_chain(path)
        path.unlink()
    for name in sorted(_expected_directories(manifest["files"]), key=lambda value: (value.count("/"), value), reverse=True):
        path = directory / name
        _safe_chain(path, directory=True)
        path.rmdir()
    _safe_chain(directory, directory=True)
    directory.rmdir()


def _stage_cleanup(directory, skills, payloads):
    """Clean only known staged bytes, including a write interrupted before manifest."""
    if not os.path.lexists(directory):
        return
    _check_container(directory, skills)
    actual, directories = _inventory(directory)
    if actual - set(payloads) or directories - _expected_directories(payloads):
        raise RemoteError("skill_conflict", "Unexpected files appeared in an installation staging directory", {"path": str(directory)})
    for name in actual:
        if (directory / name).read_bytes() != payloads[name]:
            raise RemoteError("skill_conflict", "Staged bytes changed; preserving them for inspection", {"path": str(directory / name)})
    for name in actual:
        _safe_chain(directory / name)
        (directory / name).unlink()
    for name in sorted(directories, key=lambda value: (value.count("/"), value), reverse=True):
        _safe_chain(directory / name, directory=True)
        (directory / name).rmdir()
    directory.rmdir()


def install_skill(claude_dir=None, *, skills_dir=None, binding=None, agent_host="claude-code", agent_home=None,
                  expected_manifest=_UNSET, _project=False):
    root, skills, directory = _paths(claude_dir, skills_dir=skills_dir)
    stage = skills / f".remote-mng-stage-{uuid.uuid4().hex}"
    backup = skills / f".remote-mng-backup-{uuid.uuid4().hex}"
    try:
        with _prepare_lock(skills, project=_project):
            before, previous = _inspect(root, skills, directory, project=_project)
            owner = _check_owner(previous, agent_host, agent_home, expected_manifest)
            if agent_home is not None:
                try:
                    owner = _agent_owner(agent_host, agent_home)
                except ValueError as exc:
                    raise RemoteError("invalid_skill_binding", str(exc)) from exc
            payloads, wanted = _project_files() if _project else _desired_files(binding, extension_root=root, owner=owner)
            if before["installed"]:
                _require_owned(before)
                if _project and not before["cli_compatible"]:
                    raise RemoteError("skill_version_conflict", "Upgrade the local rmg CLI before updating this project skill.",
                                      {"minimum_cli_version": before["minimum_cli_version"], "cli_version": __version__})
                if previous == wanted:
                    return {"action": "unchanged", **before}
            elif before["integrity"] != "absent":
                _require_owned(before)
            try:
                _write_files(stage, payloads, skills)
                # Recheck immediately before swapping: user edits are never
                # discarded merely because they happened after the first read.
                current, current_manifest = _inspect(root, skills, directory, project=_project)
                if current["installed"] != before["installed"] or current_manifest != previous:
                    raise RemoteError("skill_conflict", "The skill changed during installation; retry after inspecting it")
                if current["installed"]:
                    _require_owned(current)
                    _check_container(backup, skills)
                    directory.rename(backup)
                try:
                    _check_container(directory, skills)
                    stage.rename(directory)
                except Exception:
                    if backup.exists() and not os.path.lexists(directory):
                        _check_container(backup, skills)
                        _check_container(directory, skills)
                        backup.rename(directory)
                    raise
            finally:
                if os.path.lexists(stage):
                    _stage_cleanup(stage, skills, payloads)
            result = {"action": "updated" if before["installed"] else "installed",
                      **_inspect(root, skills, directory, project=_project)[0]}
            if backup.exists():
                try:
                    _remove_verified(backup, skills, project=_project)
                except (RemoteError, OSError) as exc:
                    result["cleanup_pending"] = str(backup)
                    result["issues"].append(f"Updated skill is installed; old backup could not be completely removed: {exc}")
            return result
    except Timeout as exc:
        raise RemoteError("skill_busy", "Another skill installation is in progress") from exc
    except OSError as exc:
        raise RemoteError("skill_install_failed", "Could not install the Agent skill; the previous installation was preserved when possible",
                          {"reason": str(exc), "skill_dir": str(directory), "backup_path": str(backup) if backup.exists() else None}) from exc


def uninstall_skill(claude_dir=None, *, skills_dir=None, agent_host="claude-code", agent_home=None,
                    expected_manifest=_UNSET, _project=False):
    root, skills, directory = _paths(claude_dir, skills_dir=skills_dir)
    initial, _ = _inspect(root, skills, directory, project=_project)
    if not initial["installed"] and initial["integrity"] == "absent":
        return {"action": "not_installed", **initial}
    backup = skills / f".remote-mng-remove-{uuid.uuid4().hex}"
    try:
        with _prepare_lock(skills, project=_project):
            before, manifest = _inspect(root, skills, directory, project=_project)
            _check_owner(manifest, agent_host, agent_home, expected_manifest)
            _require_owned(before)
            contents = _snapshot(directory, manifest)
            _check_container(backup, skills)
            directory.rename(backup)
            try:
                _remove_verified(backup, skills, project=_project)
            except Exception as exc:
                try:
                    if not os.path.lexists(directory):
                        _write_files(backup, contents, skills, existing=True)
                        _check_container(directory, skills)
                        backup.rename(directory)
                except Exception as recovery:
                    raise RemoteError("skill_uninstall_failed", "Uninstall failed and automatic restoration was incomplete; preserved files require inspection",
                                      {"backup_path": str(backup), "skill_dir": str(directory), "reason": str(exc), "recovery_error": str(recovery)}) from exc
                raise RemoteError("skill_uninstall_failed", "Uninstall failed; the original skill was restored", {"reason": str(exc)}) from exc
            return {"action": "uninstalled", **_inspect(root, skills, directory, project=_project)[0]}
    except Timeout as exc:
        raise RemoteError("skill_busy", "Another skill installation is in progress") from exc
    except OSError as exc:
        raise RemoteError("skill_uninstall_failed", "Could not uninstall the Agent skill", {"reason": str(exc), "skill_dir": str(directory)}) from exc

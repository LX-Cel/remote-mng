"""Files named in a workflow belong to the bound execution or transfer environment."""
from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import stat
import uuid

import asyncssh

from . import transports
from .errors import RemoteError, definite_rejection
from .file_transfer import hash_sftp_file, local_transfer_path, safe_local_name
from .transport_errors import transport_error
from .workflow_diagnostics import original_receipt
from .workflow_package import open_project_file


_OUTPUT = re.compile(r"\{\{\s*steps\.([\w-]+)\.output\s*\}\}")
# Match sets are retained in the run until the user selects a file.
_MAX_MATCHES = 128


def file_error(message, *, field=None):
    details = {"business_input": "not_sent"}
    if field:
        details["field"] = field
    return RemoteError("workflow_file_unavailable", message, details)


def local_environment_path(root, value):
    """Interpret an environment path using the manager's native filesystem only."""
    native = Path(value)
    win = PureWindowsPath(value)
    if ((not native.is_absolute() and (win.drive or win.root or value.startswith("/")))
            or (os.name != "nt" and win.drive)):
        raise file_error(f"路径 {value} 与运行管理器的系统不匹配，请检查所选环境。")
    if ".." in native.parts:
        raise file_error("请直接填写文件或目录的位置，避免使用上级路径。")
    path = native if native.is_absolute() else root / native
    if os.name == "nt" and (str(path).startswith(("\\\\?\\", "\\\\.\\")) or
                             any(not safe_local_name(part) for part in path.parts[1:])):
        raise file_error(f"所选 Windows 环境不支持这个文件名：{value}")
    return local_transfer_path(path)


def _hash_local(path):
    with open_project_file(path, portable=False) as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _existing_local(path):
    try:
        with open_project_file(path, portable=False) as stream:
            size = os.fstat(stream.fileno()).st_size
            return hashlib.file_digest(stream, "sha256").hexdigest(), size
    except (RemoteError, OSError) as exc:
        raise file_error(f"无法核对接收位置的普通文件：{path}", field="destination_dir") from exc


def _checked_count(observed):
    if len(observed) >= _MAX_MATCHES:
        raise file_error(f"匹配文件超过 {_MAX_MATCHES} 个，请缩小输出文件的匹配范围。")


def _filename_matcher(name, *, ignore_case=False):
    pattern = re.escape(name).replace(r"\*", ".*").replace(r"\?", ".")
    return re.compile(pattern, re.DOTALL | (re.IGNORECASE if ignore_case else 0)).fullmatch


def _local_files(directory, name):
    result = {}
    exact = not any(char in name for char in "*?")
    match = _filename_matcher(name, ignore_case=os.name == "nt")
    if not directory.exists():
        return result
    for path in ([directory / name] if exact else directory.iterdir()):
        if not exact and not match(path.name):
            continue
        try:
            info = path.lstat()
        except FileNotFoundError:
            if exact:
                return result
            raise file_error("读取目录时匹配的文件发生变化，请核对输出目录。") from None
        if not stat.S_ISREG(info.st_mode):
            if exact:
                raise file_error(f"输出位置需要普通文件：{path}")
            continue
        if any(ord(c) < 32 or ord(c) == 127 for c in path.name):
            raise file_error("匹配的文件名含有控制字符，请缩小匹配范围。")
        _checked_count(result)
        result[str(path)] = {"sha256": _hash_local(path), "bytes": info.st_size,
                             "stamp": [info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns]}
    return result


async def _remote_files(cfg, pattern):
    """Observe exact SFTP bytes, including same-size rebuilds in the same timestamp tick."""
    path = PurePosixPath(pattern)
    conn = await transports.connect_ssh(transports._transfer_target(cfg))
    try:
        async with asyncio.timeout(float(cfg.get("transfer_timeout", 3600))):
            sftp = await conn.start_sftp_client()
            try:
                transports.report_connected(cfg, "file")
                exact = not any(char in path.name for char in "*?")
                if exact:
                    try:
                        attrs = await sftp.lstat(str(path))
                    except asyncssh.SFTPNoSuchFile:
                        return {}
                    if attrs.type != asyncssh.FILEXFER_TYPE_REGULAR:
                        raise file_error(f"输出位置需要普通文件：{path}")
                    names = [str(path)]
                else:
                    names = []
                    match = _filename_matcher(path.name)
                    try:
                        async for entry in sftp.scandir(str(path.parent)):
                            name = entry.filename
                            if entry.attrs.type != asyncssh.FILEXFER_TYPE_REGULAR or not match(name):
                                continue
                            if name in (".", "..") or "/" in name or any(ord(c) < 32 or ord(c) == 127 for c in name):
                                raise file_error("远端目录返回了无效文件名。")
                            _checked_count(names)
                            names.append(str(path.parent / name))
                    except asyncssh.SFTPNoSuchFile:
                        if names:
                            raise file_error(f"扫描时目录已改变：{path.parent}") from None
                        return {}
                result = {}
                for name in names:
                    before = await sftp.lstat(name)
                    if before.type != asyncssh.FILEXFER_TYPE_REGULAR:
                        raise file_error(f"匹配的文件已经改变：{name}")
                    digest = await hash_sftp_file(sftp, name)
                    after = await sftp.lstat(name)
                    if (before.type, before.size, before.mtime, before.mtime_ns) != (after.type, after.size, after.mtime, after.mtime_ns):
                        raise file_error(f"读取期间文件发生变化：{name}")
                    result[name] = {"sha256": digest, "bytes": after.size, "stamp": [after.mtime, after.mtime_ns]}
                return result
            finally:
                sftp.exit()
    except (OSError, asyncssh.Error, TimeoutError) as exc:
        raise transport_error(exc, "读取工作流产物", stage="sftp") from None
    finally:
        await transports._close_ssh(conn)


class WorkflowFiles:
    def __init__(self, executor, snapshot):
        self.executor = executor
        self.snapshot = snapshot

    def _local(self, role):
        return role in self.executor.context["workspaces"]

    def _place(self, role):
        return str(self.executor._workspace(role)) if self._local(role) else self.executor._target(role)

    def _directory_and_name(self, role, value):
        if not self._local(role):
            path = PurePosixPath(value)
            if not path.is_absolute() or ".." in path.parts:
                raise file_error(f"设备上的文件需要绝对路径：{value}")
            return path.parent, path.name
        path = Path(value)
        if not path.name or ".." in path.parts:
            raise file_error(f"请选择所需文件：{value}")
        # The wildcard belongs to the file selection, not to a native filename.
        checked = local_environment_path(self.executor._workspace(role), re.sub(r"[*?]", "_", value))
        return checked.parent, path.name

    async def _observe(self, role, value):
        directory, name = self._directory_and_name(role, value)
        if self._local(role):
            return await asyncio.to_thread(_local_files, directory, name)
        target = self.executor._target(role)
        manager = self.executor.manager
        with manager.lifecycle.activity(target, "workflow.files"):
            cfg = manager.connection_target(target, "transfer")
            return await _remote_files(cfg, str(directory / name))

    async def produce(self, spec, record, command):
        role, pattern = spec["role"], spec["produces"]
        directory, _ = self._directory_and_name(role, pattern)
        key = ("file-producer", self._place(role) if not self._local(role) else "local", str(directory))
        lock = self.executor.workspace_locks.setdefault(key, asyncio.Lock())
        async with lock:
            try:
                previous = await self._observe(role, pattern)
            except (RemoteError, OSError) as exc:
                return self._read_failure(spec, pattern, exc, {})
            if skipped := self.executor._skip_before_dispatch():
                return skipped
            result = await command()
            if result["state"] != "succeeded":
                return result
            evidence = {**result.get("evidence", {}), "command_completed": True, "command_output": result.get("output", "")}
            try:
                current = await self._observe(role, pattern)
            except (RemoteError, OSError) as exc:
                return self._read_failure(spec, pattern, exc, evidence)
            changed = {p: info for p, info in current.items() if previous.get(p) != info}
            if not changed:
                return {"state": "failed", "reason": "artifact_not_created_or_updated", "evidence": evidence,
                        "error": RemoteError("artifact_not_created_or_updated",
                                    f"命令已完成，{self._place(role)} 上没有本次新建或更新的文件：{pattern}").as_dict()}
            waiting = {"state": "waiting", "candidates": sorted(changed), "evidence": {**evidence, "candidate_files": changed}}
            if len(changed) != 1:
                return {**waiting, "instruction": "请选择这次编译生成的文件。"}
            return await self.select_file(spec, {**waiting, "resource": record["resource"]}, next(iter(changed)))

    def _read_failure(self, spec, path, error, evidence):
        place = self.executor.context["bindings"][spec["role"]]
        reason = (self.executor.redact_error(spec, error)["message"] if isinstance(error, RemoteError) else type(error).__name__)
        message = f"无法在 {place} 读取 {path}：{reason}"
        failure = (RemoteError("workflow_file_unavailable", message, {"field": "produces"})
                   if evidence.get("command_completed") else file_error(message, field="produces"))
        return {"state": "failed", "error": failure.as_dict(), "evidence": evidence}

    async def _remote_copy(self, role, path, staged, direction, record, *, conflict="error", expected_destination=None,
                           legacy_upload=False):
        stage = "upload" if direction == "upload" else "download"
        target = self.executor._target(role)
        suffix = "-ow-" + record["conflict"]["id"] if expected_destination else "-" + stage
        request = record["resource"]["request_id"] + suffix
        if legacy_upload and not expected_destination:
            request = record["resource"]["request_id"]
        params = [str(staged), path, direction, "sftp", False, False, 1, conflict, False, None]
        guard = {}
        if expected_destination:
            source_sha256 = record["conflict"]["source_sha256"]
            params.extend([expected_destination, source_sha256])
            guard["expected_destination_sha256"] = expected_destination
            guard["expected_source_sha256"] = source_sha256
        self.executor._mark(record, **{stage + "_request_id": request, stage + "_target": target})
        manager = self.executor.manager
        intent = self.executor.remember_start(record, role, stage, "transfer", request,
                    params,
                    local_path=str(staged), remote_path=path, direction=direction)
        try:
            op = await manager.transfer_start(target, str(staged), path, direction=direction,
                                              conflict=conflict, request_id=request, **guard)
        except (RemoteError, OSError) as exc:
            if isinstance(exc, RemoteError) and definite_rejection(exc.as_dict()):
                raise
            # The file operation might already have changed the destination.
            # Only use the durable record for this exact intent. Never issue a second transfer.
            original = original_receipt(manager, intent)
            if original is None:
                return {"state": "unknown", "reason": stage + "_receipt_unconfirmed",
                        "error": RemoteError("workflow_transfer_unconfirmed", "未找到与本次传输完全匹配的回执，请按原请求编号核对。",
                                             {"request_id": request, "outcome": "unknown"}).as_dict()}
            op = original
        if legacy_upload:
            self.executor._mark(record, operation_id=op["id"])
        done = await self.executor._operation(record, op, stage + "_operation_id")
        if done["state"] != "succeeded":
            return {"state": done["state"], "error": done.get("error"), "reason": stage + "_unconfirmed"}
        proof = done["result"]
        if not proof.get("sha256") or proof.get("verification") != "sha256":
            return {"state": "unknown", "reason": stage + "_digest_unconfirmed"}
        return {"state": "succeeded", "evidence": {"sha256": proof["sha256"], "bytes": proof["bytes"]}}

    async def select_file(self, spec, record, path):
        role = spec["role"]
        evidence = dict(record["evidence"])
        observed = evidence.pop("candidate_files", {}).get(path)
        if not observed or path not in record.get("candidates", []):
            raise file_error("请选择原运行记录中列出的本次产物。")
        if skipped := self.executor._skip_before_dispatch():
            return skipped
        frozen = self.executor.directory / "artifacts" / ("step-" + spec["id"])
        frozen.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            if self._local(role):
                source = local_environment_path(self.executor._workspace(role), path)
                proof = await asyncio.to_thread(self.snapshot, source, frozen, native=True, expected=observed["sha256"])
            else:
                result = await self._remote_copy(role, path, frozen, "download", record)
                if result["state"] != "succeeded":
                    return {**result, "evidence": evidence}
                proof = result["evidence"]
            if proof["sha256"] != observed["sha256"] or proof["bytes"] != observed["bytes"]:
                raise file_error("所选文件已在产生后发生变化，请核对本次编译的产物。")
        except (RemoteError, OSError) as exc:
            return self._read_failure(spec, path, exc, evidence)
        return {"state": "succeeded", "output": path, "evidence": {**evidence, **proof,
                "produced_file": path, "file_role": role, "output_truncated": False}}

    async def transfer(self, spec, record):
        executor = self.executor
        src, dst = spec["from_role"], spec["role"]
        source = executor._text(spec["source"])
        source_directory, filename = self._directory_and_name(src, source)
        source = str(source_directory / filename)
        if self._local(dst):
            # A Linux filename can contain Windows separators, a drive or an alternate stream.
            # Validate the individual filename before it can change the selected destination.
            if os.name == "nt" and not safe_local_name(filename):
                raise file_error(f"源文件名无法安全保存在所选 Windows 接收目录：{filename}")
            destination = local_environment_path(executor._workspace(dst), spec["destination_dir"]) / filename
        else:
            destination = PurePosixPath(spec["destination_dir"]) / filename
            if not destination.is_absolute() or ".." in destination.parts:
                raise file_error("设备的接收目录需要绝对路径。")
        executor._mark(record, source_role=src, destination_role=dst, source_location=self._place(src),
                       destination_location=self._place(dst), source_path=source, destination_path=str(destination))
        expected = executor.context.get("verification", {}).get("artifacts", {}).get(spec["id"])
        staged = executor.directory / "uploads" / record["resource"]["request_id"]
        frozen = None
        match = _OUTPUT.fullmatch(spec["source"])
        if match:
            parent = next(s for s in executor.run["steps"] if s["id"] == match[1])
            origin_spec = next(s for s in executor.context["definition"]["steps"] if s["id"] == parent["id"])
            proof = parent.get("evidence", {})
            old_artifact = (origin_spec.get("artifact") and proof.get("artifact") == parent["output"]
                            and proof.get("workspace") == src)
            old_upload = (origin_spec["kind"] == "transfer" and "from_role" not in origin_spec
                          and origin_spec["role"] == src and proof.get("verification") == "sha256")
            owned = (proof.get("file_role") == src and source in {proof.get("produced_file"), proof.get("delivered_file")})
            if not (old_artifact or old_upload or owned) or not proof.get("sha256"):
                raise file_error("请选择来源环境中，本次运行已经确认的文件。")
            expected = proof["sha256"]
            if old_artifact or proof.get("produced_file"):
                frozen = executor.directory / "artifacts" / ("step-" + parent["id"])
        if frozen:
            # The immutable snapshot belongs only to this run. Transmit those
            # verified bytes directly instead of making a second package-sized copy.
            if await asyncio.to_thread(_hash_local, frozen) != expected:
                raise file_error("本次运行保留的文件已改变，未写入目标环境。")
            if not self._local(src) and owned:
                # Retain the actual download, without counting it as another transfer.
                download = parent.get("resource", {}).get("download_operation_id")
                if download:
                    executor._mark(record, snapshot_download_operation_id=download)
            staged = frozen
            digest = {"sha256": expected, "bytes": proof["bytes"]}
        elif self._local(src):
            origin = local_environment_path(executor._workspace(src), source)
            if not origin.is_file():
                raise file_error(f"找不到要传输的源文件：{origin}", field="source")
            digest = await asyncio.to_thread(self.snapshot, origin, staged, native=True, expected=expected)
        else:
            staged.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            result = await self._remote_copy(src, source, staged, "download", record)
            if result["state"] != "succeeded":
                return result
            digest = result["evidence"]
            if expected is not None and expected != digest["sha256"]:
                raise file_error("源文件已变化，未写入目标环境。")
        return await self.deliver(spec, record, staged, digest)

    def _conflict(self, record, staged, digest, existing_hash, size):
        info = record["resource"]
        conflict = {key: info[key] for key in ("source_location", "source_path", "destination_location", "destination_path")}
        conflict.update(id=uuid.uuid4().hex, source_sha256=digest["sha256"], source_bytes=digest["bytes"],
                        destination_sha256=existing_hash, destination_bytes=size)
        if info.get("upload_operation_id"):
            conflict["operation_id"] = info["upload_operation_id"]
        if "conflict_resolution" in record:
            record.setdefault("previous_conflicts", []).append(
                {"conflict": record["conflict"], "resolution": record.pop("conflict_resolution")}
            )
        info["staged_relative_path"] = staged.relative_to(self.executor.directory).as_posix()
        return {"state": "waiting", "conflict": conflict, "instruction": "接收位置已有同名文件，内容不同。"}

    async def overwrite(self, spec, record):
        info = record["resource"]
        conflict = record["conflict"]
        staged = self.executor.directory / info["staged_relative_path"]
        digest = {"sha256": conflict["source_sha256"], "bytes": conflict["source_bytes"]}
        try:
            actual = await asyncio.to_thread(_hash_local, staged)
        except (RemoteError, OSError) as exc:
            raise file_error("本次运行保留的待传文件不可读，未覆盖目标。", field="source") from exc
        if actual != digest["sha256"]:
            raise file_error("本次运行保留的待传文件已变化，未覆盖目标。", field="source")
        return await self.deliver(spec, record, staged, digest, expected_destination=conflict["destination_sha256"])

    def _observed_conflict(self, record, staged, digest, details):
        manifest = details.get("manifest") or []
        if len(manifest) == 1:
            details = (manifest[0].get("error") or {}).get("details") or details
        old, size = details.get("destination_sha256"), details.get("destination_bytes")
        if (isinstance(old, str) and re.fullmatch("[a-f0-9]{64}", old) and old != digest["sha256"]
                and type(size) is int and size >= 0):
            return self._conflict(record, staged, digest, old, size)
        return None

    async def deliver(self, spec, record, staged, digest, *, expected_destination=None):
        executor = self.executor
        if skipped := executor._skip_before_dispatch():
            return skipped
        self._place(spec.get("from_role") or spec["workspace"])
        dst = spec["role"]
        self._place(dst)
        destination = record["resource"]["destination_path"]
        overwrite = expected_destination is not None or spec.get("overwrite", False)
        if self._local(dst):
            destination = local_environment_path(executor._workspace(dst), destination)
            if not destination.parent.is_dir():
                raise file_error(f"接收目录不存在：{destination.parent}", field="destination_dir")
            existing = not overwrite and destination.exists()
            if not existing:
                guard = {"expected_destination_sha256": expected_destination} if expected_destination else {}
                try:
                    await asyncio.to_thread(self.snapshot, staged, destination, native=True, expected=digest["sha256"],
                                            publish=True, overwrite=overwrite, **guard)
                except RemoteError as error:
                    if expected_destination and error.code == "destination_changed":
                        renewed = self._observed_conflict(record, staged, digest, error.details)
                        if renewed:
                            return renewed
                        raise file_error(error.message, field="destination_dir") from error
                    if error.code != "already_exists" or overwrite:
                        raise
                    existing = True
            if existing:
                old, size = await asyncio.to_thread(_existing_local, destination)
                if old != digest["sha256"]:
                    return self._conflict(record, staged, digest, old, size)
        else:
            result = await self._remote_copy(dst, str(destination), staged, "upload", record,
                                             conflict="overwrite" if overwrite else "skip-identical",
                                             expected_destination=expected_destination, legacy_upload="from_role" not in spec)
            if result["state"] != "succeeded":
                error = result.get("error") or {}
                conflict_code = "destination_changed" if expected_destination else "content_conflict"
                if result["state"] == "failed" and error.get("code") == conflict_code:
                    waiting = self._observed_conflict(record, staged, digest, error.get("details") or {})
                    if waiting:
                        return waiting
                return result
            if result["evidence"]["sha256"] != digest["sha256"]:
                return {"state": "unknown", "reason": "remote_digest_unconfirmed", "evidence": digest}
        return {"state": "succeeded", "output": str(destination), "evidence": {**digest, "verification": "sha256",
                "delivered_file": str(destination), "file_role": dst}}

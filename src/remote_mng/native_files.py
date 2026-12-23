"""File workspace operations for authenticated local clients, without HTTP or a UI token."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import tempfile
from pathlib import Path, PurePosixPath

from .console_files import MAX_FILE_BYTES, ensure_console_files
from .console_http import console_name
from .errors import RemoteError
from .file_transfer import local_transfer_path, publish_local
from .rpc_dispatch import call_handler
from .session_identity import REQUEST_SOURCE, request_actor
from .start_requests import parameters_hash, validate_relay_bindings
from .workflow_package import open_project_file


class NativeFiles:
    def __init__(self, manager):
        self.manager = manager
        self.files = ensure_console_files(manager)

    async def call(self, method, params):
        handlers = {
            "file.relay": self.relay, "file.history": self.history, "file.status": self.status,
            "file.request.get": self.request_get, "file.resolve": self.resolve,
            "file.retry": self.files.relay.retry, "file.cancel": self.files.relay.cancel,
            "file.save": self.save, "file.cleanup": self.cleanup,
        }
        if method not in handlers:
            raise RemoteError("unknown_method", f"Unknown method: {method}")
        if method == "file.relay":
            validate_relay_bindings(params)
        result = await call_handler(method, handlers[method], params)
        if method in {"file.resolve", "file.retry", "file.cancel"}:
            self.audit(method, resource_id=result["operation_id"], target=result["target"])
        return result

    def audit(self, action, **details):
        self.files.audit(action, source=REQUEST_SOURCE.get(), created_by=request_actor(), **details)

    async def relay(self, source_target, source_remote_path, target, remote_path, request_id, expected_revision=None,
                    expected_source_generation=None, expected_source_config_fingerprint=None,
                    expected_target_generation=None, expected_target_config_fingerprint=None):
        if isinstance(remote_path, str) and remote_path.endswith("/") and isinstance(source_remote_path, str):
            remote_path += PurePosixPath(source_remote_path).name
        with self.manager.config.lock:
            source = self.manager.target_check_binding(console_name(source_target), expected_source_generation,
                                                       expected_source_config_fingerprint)
            destination = self.manager.target_check_binding(console_name(target), expected_target_generation,
                                                            expected_target_config_fingerprint)
            revision = self.files.revision() if expected_revision is None else expected_revision
        return await self.files.start({
            "direction": "relay", "request_id": request_id, "expected_revision": revision,
            "source_target": source_target, "source_remote_path": source_remote_path,
            "expected_source_generation": source["target_generation"],
            "expected_source_config_fingerprint": source["target_config_fingerprint"],
            "target": target, "remote_path": remote_path,
            "expected_target_generation": destination["target_generation"],
            "expected_target_config_fingerprint": destination["target_config_fingerprint"],
        }, native=True)

    def history(self, limit=25, cursor=None, query="", state=None):
        if (type(limit) is not int or not 1 <= limit <= 100 or not isinstance(query, str)
                or cursor is not None and (not isinstance(cursor, str) or len(cursor) > 1024)
                or state is not None and (not isinstance(state, str) or len(state) > 64)):
            raise RemoteError("invalid_params", "使用 1..100 条记录和上次返回的游标")
        return self.files.history(limit, cursor, query, state)

    def status(self, operation_id):
        return self.files.summary(self.files.operation(operation_id))

    def request_get(self, request_id):
        shared = self.files.request_record(request_id)
        try:
            direct = self.manager.operation_request_get(request_id)
        except RemoteError as exc:
            if exc.code != "not_found":
                raise
            direct = None
        if direct and direct["kind"] == "transfer":
            if shared and shared.get("operation_id") != direct["id"]:
                raise RemoteError("request_conflict", "存在同名的传输请求，请用文件历史中的操作编号查询")
            return self.files.summary(direct, shared)
        if shared:
            return self.files.summary(shared)
        raise RemoteError("not_found", "尚未查到传输回执，请核对原请求，不要自动重发")

    async def resolve(self, operation_id, conflict_id, action):
        return await self.files.relay.resolve(operation_id, {"conflict_id": conflict_id, "action": action})

    async def save(self, operation_id, local_path):
        destination = local_transfer_path(local_path)
        if destination.resolve().is_relative_to(self.files.root.resolve()):
            raise RemoteError("unsafe_path", "请将文件保存到暂存目录以外")
        with self.files.download(operation_id) as (source, owner, record):
            # The reader lease must outlive the copy even if the client disconnects.
            task = asyncio.create_task(asyncio.to_thread(_save_download, source, destination, record["result"]))
            try:
                receipt = await asyncio.shield(task)
            except asyncio.CancelledError:
                with contextlib.suppress(Exception):
                    await task
                raise
            self.audit("files.download.save", resource_id=operation_id, target=owner["target"])
            return {"operation_id": operation_id, "state": "succeeded", **receipt}

    async def cleanup(self, apply=False, expected_plan=None, expired_only=False):
        if (type(apply) is not bool or type(expired_only) is not bool
                or apply and (not isinstance(expected_plan, str) or not expected_plan)
                or not apply and expected_plan is not None):
            raise RemoteError("invalid_params", "清理需先预览，再确认原计划编号")
        async with self.files.lock:
            candidates, kept = self.files.cleanup_candidates(expired_only=expired_only)
            plan = {"plan_id": parameters_hash([expired_only, candidates]), "eligible_count": len(candidates),
                    "kept_active_or_recent": kept, "expired_only": expired_only}
            if not apply:
                return {**plan, "applied": False}
            if plan["plan_id"] != expected_plan:
                raise RemoteError("file_cache_cleanup_conflict", "暂存文件已发生变化，请重新预览", plan)
            # Never expand the confirmed set, even at an expiry boundary.
            total = sum(self.files.remove_cache(cache_id) for cache_id in candidates)
            self.audit("files.cache.cleanup", removed_files=len(candidates))
            return {**plan, "applied": True, "removed_files": len(candidates), "freed_bytes": total}


def _save_download(source, destination, result):
    """Copy the selected cache entry once. Never replace a local file or re-read the device."""
    temporary = None
    digest, size = hashlib.sha256(), 0
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as output:
            temporary = Path(output.name)
            with open_project_file(source, portable=False) as stream:
                while chunk := stream.read(128 * 1024):
                    size += len(chunk)
                    if size > MAX_FILE_BYTES:
                        raise RemoteError("file_too_large", "暂存文件超过大小限制")
                    output.write(chunk)
                    digest.update(chunk)
        if (result.get("bytes") != size or result.get("verification") == "sha256"
                and result.get("sha256") != digest.hexdigest()):
            raise RemoteError("source_changed", "暂存文件与下载回执不匹配，未保存")
        publish_local(temporary, destination, False)
        return {"bytes": size, "local_sha256": digest.hexdigest(), "verification": result.get("verification")}
    except RemoteError as exc:
        if exc.code == "invalid_workflow_package":
            raise RemoteError("source_changed", "无法确认暂存文件的身份，未保存") from None
        raise
    except OSError as exc:
        raise RemoteError("file_save_failed", "无法保存文件，请核对本机目标目录和权限") from exc
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)

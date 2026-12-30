"""Developer file transfers with bounded staging and durable request identities.

Only browser-selected bytes and server-generated cache IDs can cross the local
file boundary. A browser never supplies a local path to the shared transfer API.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import time
import uuid

from aiohttp import web
from aiohttp.helpers import content_disposition_header

from .console_http import (
    CONSOLE_HEADERS,
    console_name,
    console_number,
    console_result,
    read_console_object,
)
from .console_relay import ConsoleRelay
from .errors import RemoteError
from .redact import public_record
from .session_identity import REQUEST_SOURCE


MAX_FILE_BYTES = 512 * 1024 * 1024
CACHE_MAX_BYTES = 2 * 1024 * 1024 * 1024
RETENTION_SECONDS = 24 * 60 * 60
_ACTIVE = {"running", "pending", "queued"}
_CACHE_KIND = "console_file_cache"
_REQUEST_KIND = "console_file_request"
_OPAQUE = re.compile(r"[a-f0-9]{32}")
_RELAY_FIELDS = {"source_target", "source_remote_path", "expected_source_generation",
                 "expected_source_config_fingerprint"}
_FIELDS = {"request_id", "target", "direction", "remote_path", "upload_id", "overwrite",
           "protocol", "expected_revision", "expected_target_generation", "expected_target_config_fingerprint"} | _RELAY_FIELDS


def _remote_path(value):
    if (not isinstance(value, str) or not value.startswith("/") or len(value) > 4096
            or any(char in value for char in "\x00\r\n") or value.endswith("/")):
        raise RemoteError("invalid_path", "请填写包含文件名的远端绝对路径，例如 /tmp/package.tar.gz")
    if PurePosixPath(value).name in {".", "..", ""} or ".." in PurePosixPath(value).parts:
        raise RemoteError("invalid_path", "远端文件路径不能包含父目录跳转")
    return value


def _filename(value):
    if (not isinstance(value, str) or not value or len(value) > 255 or value in {".", ".."}
            or any(char in value for char in "/\\") or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise RemoteError("invalid_filename", "请选择一个普通文件；文件名不能包含目录或控制字符")
    return value


def _plain(info):
    return not (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 1024))


class ConsoleFiles:
    def __init__(self, manager):
        self.manager = manager
        self.store = manager.store
        self.lock = asyncio.Lock()
        self.requests = {}
        self.reserved = {}
        self.serving = {}
        self.relay = ConsoleRelay(self)

    @property
    def root(self):
        return Path(self.manager.config.home) / "console-files"

    def directory(self):
        self.root.mkdir(mode=0o700, exist_ok=True)
        info = self.root.lstat()
        if not _plain(info) or not stat.S_ISDIR(info.st_mode):
            raise RemoteError("unsafe_path", "文件暂存目录不是普通目录，请检查本机安装环境")
        return self.root

    def path(self, cache_id):
        if not isinstance(cache_id, str) or not _OPAQUE.fullmatch(cache_id):
            raise RemoteError("invalid_params", "Invalid file cache identifier")
        return self.directory() / (cache_id + ".bin")

    def cached(self, cache_id):
        value = self.store.get("console-file-cache-" + str(cache_id))
        if value.get("kind") != _CACHE_KIND or value.get("cache_id") != cache_id:
            raise RemoteError("not_found", "没有找到该暂存文件")
        return value

    def cache_available(self, cache_id, cache=None):
        try:
            cache = self.cached(cache_id) if cache is None else cache
            if cache.get("cache_id") != cache_id or cache.get("removed"):
                return False
            info = self.path(cache_id).lstat()
            return _plain(info) and stat.S_ISREG(info.st_mode) and info.st_size <= MAX_FILE_BYTES
        except (RemoteError, OSError):
            return False

    def revision(self):
        return self.manager.config._revision(self.manager.config.read())

    def limits(self):
        return {"max_file_bytes": MAX_FILE_BYTES, "cache_max_bytes": CACHE_MAX_BYTES,
                "retention_seconds": RETENTION_SECONDS}

    def audit(self, action, *, source="developer_console", **fields):
        self.store.put({"id": "console-" + uuid.uuid4().hex, "kind": "console_audit", "action": action,
                        "source": source, "state": fields.pop("state", "succeeded"),
                        "observed_at": time.time(), **fields})

    @staticmethod
    def request_key(request_id):
        console_name(request_id, task=True)
        return "console-file-request-" + hashlib.sha256(request_id.encode()).hexdigest()

    def request_record(self, request_id):
        key = self.request_key(request_id)
        try:
            return self.store.get(key)
        except RemoteError as exc:
            if exc.code != "not_found":
                raise
            return None

    def operation(self, operation_id):
        record = self.store.get(console_name(operation_id, task=True))
        if record.get("kind") != "transfer":
            raise RemoteError("not_found", "没有找到该文件传输记录")
        return record

    def owner(self, operation_id):
        row = self.store.db.execute("""SELECT data FROM records WHERE kind='console_file_request'
            AND json_extract(data,'$.operation_id')=? ORDER BY rowid DESC LIMIT 1""", (operation_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def clean_public(self, value, local_path=None):
        if isinstance(value, dict):
            return {k: self.clean_public(v, local_path) for k, v in public_record(value).items()
                    if k not in {"local_path", "source_path", "destination_path", "cache_path", "manifest"}}
        if isinstance(value, list):
            return [self.clean_public(v, local_path) for v in value]
        if isinstance(value, str):
            for private in (local_path, str(self.manager.config.home), str(self.root)):
                if private:
                    value = value.replace(private, "[本地暂存目录]")
        return value

    def summary(self, record, owner=None, *, owner_known=False, cache=None):
        operation_id = record.get("operation_id") if record.get("kind") == _REQUEST_KIND else record.get("id")
        if record.get("kind") == _REQUEST_KIND:
            owner = record
            if operation_id:
                record = self.operation(operation_id)
        if owner is None and operation_id and not owner_known:
            owner = self.owner(operation_id)
        fields = ("id", "state", "direction", "target", "remote_path", "source", "created_at", "updated_at",
                  "progress", "result", "error", "config_revision", "reason")
        if record.get("direction") == "relay":
            fields += ("source_target", "source_remote_path", "retryable")
        result = {field: record[field] for field in fields if field in record}
        result["operation_id"] = operation_id
        result["request_id"] = (owner or record).get("request_id")
        result["name"] = owner.get("name") if owner else PurePosixPath(record.get("remote_path") or "file").name
        result["size"] = (record.get("result") or {}).get("bytes", (record.get("progress") or {}).get("total_bytes"))
        if result["size"] is None and owner:
            result["size"] = owner.get("size")
        result["can_download"] = bool(owner and owner.get("direction") == "download"
                                      and record.get("state") == "succeeded"
                                      and self.cache_available(owner["cache_id"], cache))
        if owner and owner.get("direction") == "download" and record.get("state") == "succeeded":
            result["cache_expired"] = not result["can_download"]
        if owner and record.get("direction") == "relay" and (record.get("state") == "waiting" or result.get("retryable")):
            if not self.cache_available(owner["cache_id"], cache):
                result.pop("retryable", None)
                if record["state"] == "waiting":
                    result.update(state="failed", error={"code": "file_cache_expired", "message": "源文件暂存已清理，请重新选择文件"})
        local_path = record.get("local_path")
        result = self.clean_public(result, local_path)
        if record.get("direction") == "relay" and result.get("state") == "waiting":
            conflict = record["conflict"]
            result["conflict"] = {
                "id": conflict["id"], "destination_sha256": conflict["destination_sha256"],
                "destination_path": self.clean_public(conflict["destination_path"], local_path),
            }
            for field in ("source_sha256", "source_bytes", "destination_bytes", "copy_candidate"):
                if field in conflict:
                    result["conflict"][field] = self.clean_public(conflict[field], local_path)
        return result

    def history(self, limit=100, cursor=None, query="", state=None):
        where = ["(r.kind='transfer' OR (r.kind='console_file_request' AND json_extract(r.data,'$.operation_id') IS NULL))"]
        params = []
        if cursor is not None:
            try:
                created, id = json.loads(cursor)
                if (type(created) not in (float, int) or not -2**63 <= created < 2**63
                        or not isinstance(id, str) or not 1 <= len(id) <= 200):
                    raise ValueError
            except (ValueError, TypeError):
                raise RemoteError("invalid_params", "Invalid transfer history cursor") from None
            where.append("(json_extract(r.data,'$.created_at'),r.id) < (?,?)")
            params.extend((created, id))
        if query:
            if len(query) > 256:
                raise RemoteError("invalid_params", "Search text must be at most 256 characters")
            where.append("""(instr(lower(r.id),lower(?)) OR instr(lower(json_extract(r.data,'$.target')),lower(?))
                OR instr(lower(json_extract(r.data,'$.remote_path')),lower(?))
                OR instr(lower(json_extract(r.data,'$.source_target')),lower(?))
                OR instr(lower(json_extract(r.data,'$.source_remote_path')),lower(?))
                OR instr(lower(json_extract(r.data,'$.request_id')),lower(?))
                OR instr(lower(json_extract(o.data,'$.request_id')),lower(?))
                OR instr(strftime('%Y-%m-%d',json_extract(r.data,'$.created_at'),'unixepoch','localtime'),?))""")
            params.extend([query] * 8)
        if state:
            where.append("json_extract(r.data,'$.state')=?")
            params.append(state)
        # Scan the ordered transfer index and seek each owner. Unary + removes
        # TEXT affinity from the RHS so SQLite can seek the JSON expression index.
        rows = self.store.db.execute("""SELECT r.data,o.data,c.data FROM records AS r INDEXED BY records_file_history
            LEFT JOIN records AS o ON o.rowid=(SELECT own.rowid FROM records own INDEXED BY records_file_owner
                WHERE own.kind='console_file_request' AND json_extract(own.data,'$.operation_id')=+r.id ORDER BY own.rowid DESC LIMIT 1)
            LEFT JOIN records AS c ON c.id='console-file-cache-' || json_extract(o.data,'$.cache_id')
                AND c.kind='console_file_cache' WHERE """ + " AND ".join(where) +
            " ORDER BY json_extract(r.data,'$.created_at') DESC,r.id DESC LIMIT ?", (*params, limit + 1)).fetchall()
        page = []
        last = None
        for raw, owner, cache in rows[:limit]:
            last = json.loads(raw)
            page.append(self.summary(last, json.loads(owner) if owner else None, owner_known=True,
                                     cache=json.loads(cache) if cache else {}))
        more = len(rows) > limit
        return {"transfers": page, "truncated": more,
                "next_cursor": json.dumps([last["created_at"], last["id"]]) if more else None,
                "limits": self.limits(), "config_revision": self.revision()}

    def active_cache(self, cache):
        cache_id = cache["cache_id"]
        if cache_id in self.reserved or cache_id in self.serving:
            return True
        for request in self.store.list(_REQUEST_KIND):
            if request.get("cache_id") != cache_id:
                continue
            if request.get("id") in self.requests:
                return True
            if request.get("operation_id"):
                try:
                    operation = self.operation(request["operation_id"])
                    if operation.get("state") in _ACTIVE or (
                            operation.get("direction") == "relay" and operation.get("state") == "waiting"
                            and time.time() - cache.get("created_at", time.time()) < RETENTION_SECONDS):
                        return True
                except RemoteError:
                    return True
        return False

    def _target_cache_plan(self, name, generation):
        """Read a bounded ownership graph; preview never creates a directory.

        Cache records have no target: one staged upload can be sent to multiple
        devices. Only immutable request/operation bindings establish ownership.
        Missing or conflicting bindings therefore never authorize deletion.
        """
        if not isinstance(name, str) or not name or not isinstance(generation, str) or not generation:
            raise RemoteError("invalid_argument", "设备缓存清理需要明确的设备身份")
        selected = (name, generation)
        owners, affected = {}, set()
        for request in self.store.list(_REQUEST_KIND):
            cache_id = request.get("cache_id")
            if not isinstance(cache_id, str):
                continue
            identities = [(request.get("target"), request.get("target_generation"))]
            operation_id = request.get("operation_id")
            missing_operation = False
            if operation_id:
                try:
                    operation = self.operation(operation_id)
                    identities.append((operation.get("target"), operation.get("target_generation")))
                except RemoteError:
                    missing_operation = True
            explicit = [item for item in identities if all(isinstance(part, str) and part for part in item)]
            # An unbound legacy request can use its bound operation as evidence,
            # but conflicting names/generations are not silently repaired here.
            target_names = {item[0] for item in identities if item[0]}
            bound = explicit[0] if explicit and len(set(explicit)) == 1 and len(target_names) == 1 and not missing_operation else None
            if request.get("direction") == "relay":
                origin = (request.get("source_target"), request.get("source_target_generation"))
                recorded = ((operation.get("source_target"), operation.get("source_target_generation"))
                            if operation_id and not missing_operation else None)
                if origin[0] == name or recorded and recorded[0] == name:
                    affected.add(cache_id)
                    bound = selected if bound and origin == recorded == selected else None
            if selected in identities or (name in target_names and not explicit):
                affected.add(cache_id)
            owners.setdefault(cache_id, []).append({"request_id": request["id"], "binding": bound,
                                                    "state": request.get("state"), "operation_id": operation_id})
        caches = {item.get("cache_id"): item for item in self.store.list(_CACHE_KIND)}
        retained, blockers, eligible, evidence = [], [], [], []

        def retain(cache_id, reason, message, *, block=False):
            retained.append({"cache_id": cache_id, "reason": reason, "message": message})
            if block:
                blockers.append({"kind": "file_cache", "id": cache_id, "state": reason,
                                 "message": message, "view": "files"})

        for cache_id in sorted(affected):
            cache = caches.get(cache_id)
            bindings = owners[cache_id]
            if cache and cache.get("removed"):
                continue
            evidence.append({"cache_id": cache_id, "owners": bindings})
            if any(item["binding"] not in (None, selected) for item in bindings):
                retain(cache_id, "shared", "保留：该暂存文件还属于其它设备或该设备的历史身份")
                continue
            if (any(item["binding"] is None for item in bindings) or not cache
                    or cache.get("id") != "console-file-cache-" + cache_id):
                retain(cache_id, "ownership_unknown", "保留：暂存文件的完整归属无法确认")
                continue
            if not _OPAQUE.fullmatch(cache_id):
                retain(cache_id, "unsafe_path", "暂存记录的文件编号异常，未删除任何外部路径", block=True)
                continue
            if self.active_cache(cache):
                retain(cache_id, "active", "该设备的暂存文件正在上传、传输或保存，请等待完成后重试", block=True)
                continue
            files = []
            try:
                try:
                    root_info = self.root.lstat()
                except FileNotFoundError:
                    root_info = None
                if root_info is not None:
                    if not _plain(root_info) or not stat.S_ISDIR(root_info.st_mode):
                        raise RemoteError("unsafe_path", "暂存目录异常，未删除任何外部路径")
                    path = self.root / (cache_id + ".bin")
                    candidates = [path, *sorted(self.root.glob(path.name + ".remote-mng-*.partial"))]
                    partial = re.compile(re.escape(path.name) + r"\.remote-mng-[a-f0-9]{32}\.partial\Z")
                    for candidate in candidates:
                        if candidate != path and not partial.fullmatch(candidate.name):
                            raise RemoteError("unsafe_path", "暂存目录中存在无法确认归属的临时文件")
                        try:
                            info = candidate.lstat()
                        except FileNotFoundError:
                            continue
                        if not _plain(info) or not stat.S_ISREG(info.st_mode):
                            raise RemoteError("unsafe_path", "暂存文件不是工具管理的普通文件，未进行删除")
                        files.append({"name": candidate.name, "bytes": info.st_size,
                                      "identity": [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]})
            except (OSError, RemoteError):
                retain(cache_id, "unsafe_path", "无法安全清理暂存路径，请检查文件权限或异常链接后重试", block=True)
                continue
            eligible.append({"cache_id": cache_id, "record_id": cache["id"], "files": files})
        snapshot = {"target": name, "generation": generation, "ownership": evidence,
                    "eligible": eligible, "retained": retained, "blockers": blockers}
        plan_id = hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        public = {"plan_id": plan_id, "eligible_count": len(eligible),
                  "eligible_bytes": sum(file["bytes"] for item in eligible for file in item["files"]),
                  "deleted_count": 0, "deleted_files": 0, "deleted_bytes": 0,
                  "retained": retained, "blockers": blockers, "errors": []}
        return public, eligible

    def preview_target(self, name, generation):
        """Describe only this device generation's exclusive, idle caches."""
        return self._target_cache_plan(name, generation)[0]

    def cleanup_target(self, name, generation, expected_plan=None):
        """Synchronously clean before device-config commit, with retryable errors.

        Called on the manager's event loop after lifecycle guards have closed
        reviewed sessions. No await separates the final activity check, unlink
        and configuration commit, so browser transfers cannot acquire the same
        bytes between these steps. Keep request/cache tombstones for dedup.
        """
        result, eligible = self._target_cache_plan(name, generation)
        if expected_plan is not None and expected_plan != result["plan_id"]:
            raise RemoteError("file_cache_cleanup_conflict", "设备暂存文件已变化，请重新查看删除预览", {"cache_cleanup": result})
        if result["blockers"]:
            code = "file_cache_in_use" if any(item["state"] == "active" for item in result["blockers"]) else "file_cache_cleanup_unsafe"
            raise RemoteError(code, "设备暂存文件尚不能安全清理，设备配置已保留，请处理后重试", {"cache_cleanup": result})
        for item in eligible:
            cache_id = item["cache_id"]
            try:
                for file in item["files"]:
                    root = self.root.lstat()
                    if not _plain(root) or not stat.S_ISDIR(root.st_mode):
                        raise RemoteError("unsafe_path", "暂存目录已变化")
                    path = self.root / file["name"]
                    try:
                        info = path.lstat()
                    except FileNotFoundError:
                        continue  # A previously interrupted cleanup is retryable.
                    identity = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
                    if not _plain(info) or not stat.S_ISREG(info.st_mode) or identity != file["identity"]:
                        raise RemoteError("unsafe_path", "暂存文件已变化")
                    path.unlink()
                    result["deleted_files"] += 1
                    result["deleted_bytes"] += info.st_size
                self.store.update(item["record_id"], removed=True, state="removed", removed_reason="device_deleted")
                result["deleted_count"] += 1
            except Exception as exc:
                code = exc.code if isinstance(exc, RemoteError) else "file_cleanup_failed"
                result["errors"].append({"cache_id": cache_id, "code": code})
                result["retained"].append({"cache_id": cache_id, "reason": "cleanup_failed",
                                           "message": "该缓存未全部清理，设备配置已保留，可重试删除"})
                raise RemoteError("file_cache_cleanup_failed", "部分暂存文件未能清理，设备配置已保留，可重试删除",
                                  {"cache_cleanup": result}) from None
        return result

    def cleanup_candidates(self, *, expired_only=False):
        candidates, kept = [], 0
        for cache in self.store.list(_CACHE_KIND):
            if cache.get("removed"):
                continue
            if self.active_cache(cache) or (expired_only and time.time() - cache.get("created_at", time.time()) < RETENTION_SECONDS):
                kept += 1
                continue
            candidates.append(cache["cache_id"])
        return sorted(candidates), kept

    def cleanup(self, *, expired_only=False):
        self.directory()
        candidates, kept = self.cleanup_candidates(expired_only=expired_only)
        total = sum(self.remove_cache(cache_id) for cache_id in candidates)
        return {"removed_files": len(candidates), "freed_bytes": total, "kept_active_or_recent": kept}

    def remove_cache(self, cache_id):
        cache = self.cached(cache_id)
        path = self.path(cache_id)
        total = 0
        # Flat, generated names only. Never follow links or remove directories.
        prefix = path.name + ".remote-mng-"
        partials = [candidate for candidate in self.root.glob(prefix + "*.partial")
                    if _OPAQUE.fullmatch(candidate.name.removeprefix(prefix).removesuffix(".partial"))]
        for candidate in (path, *partials):
            try:
                info = candidate.lstat()
                if _plain(info) and stat.S_ISREG(info.st_mode):
                    candidate.unlink()
                    total += info.st_size
            except FileNotFoundError:
                pass
        self.store.update(cache["id"], removed=True, state="removed")
        return total

    def reserve(self, cache_id):
        self.cleanup(expired_only=True)
        used = 0
        count = 0
        for path in self.directory().iterdir():
            info = path.lstat()
            if _plain(info) and stat.S_ISREG(info.st_mode):
                used += info.st_size
                count += 1
        # Reservations include space still to be received. Counting written
        # bytes too is deliberately conservative during concurrent transfers.
        if count >= 256 or used + sum(self.reserved.values()) + MAX_FILE_BYTES > CACHE_MAX_BYTES:
            raise RemoteError("file_cache_full", "本机文件暂存空间不足，请先清理已结束的传输缓存")
        self.reserved[cache_id] = MAX_FILE_BYTES

    async def upload(self, request):
        if request.content_type != "multipart/form-data":
            raise RemoteError("invalid_params", "请选择一个文件上传")
        cache_id = uuid.uuid4().hex
        path = self.path(cache_id)
        async with self.lock:
            self.reserve(cache_id)
        complete = False
        try:
            reader = await request.multipart()
            part = await reader.next()
            if part is None or part.name != "file" or part.filename is None:
                raise RemoteError("invalid_params", "一次只能暂存一个 file 文件字段")
            name = _filename(part.filename)
            self.store.put({"id": "console-file-cache-" + cache_id, "kind": _CACHE_KIND, "state": "pending",
                            "cache_id": cache_id, "direction": "upload", "name": name})
            digest, size = hashlib.sha256(), 0
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
            with os.fdopen(os.open(path, flags, 0o600), "wb") as stream:
                while chunk := await part.read_chunk(65536):
                    size += len(chunk)
                    if size > MAX_FILE_BYTES:
                        raise RemoteError("file_too_large", "单个文件不能超过 512 MiB，请通过 Agent/CLI 传输更大的文件")
                    stream.write(chunk)
                    digest.update(chunk)
            if await reader.next() is not None:
                raise RemoteError("invalid_params", "一次只能上传一个文件，不能附带其他字段")
            self.store.put({"id": "console-file-cache-" + cache_id, "kind": _CACHE_KIND, "state": "ready",
                            "cache_id": cache_id, "direction": "upload", "name": name,
                            "size": size, "sha256": digest.hexdigest()})
            complete = True
            self.audit("files.upload.stage", resource_id=cache_id)
            return {"upload_id": cache_id, "name": name, "size": size, "sha256": digest.hexdigest()}
        finally:
            self.reserved.pop(cache_id, None)
            if not complete:
                with contextlib.suppress(FileNotFoundError):
                    path.unlink()
                with contextlib.suppress(RemoteError):
                    self.store.update("console-file-cache-" + cache_id, removed=True, state="removed")

    def normalize(self, params):
        request_id = console_name(params.get("request_id"), task=True)
        target = console_name(params.get("target"))
        if params.get("direction") not in {"upload", "download", "relay"}:
            raise RemoteError("invalid_params", "请选择文件传输方向")
        if params.get("protocol", "sftp") not in {"sftp", "scp"}:
            raise RemoteError("invalid_params", "选择 SFTP 或 SCP")
        if type(params.get("overwrite", False)) is not bool:
            raise RemoteError("invalid_params", "覆盖选项必须明确为 true 或 false")
        revision = params.get("expected_revision")
        if not isinstance(revision, str) or not revision or len(revision) > 128:
            raise RemoteError("config_conflict", "请先刷新设备配置，再确认文件传输")
        normalized = {"request_id": request_id, "target": target, "direction": params["direction"],
                      "remote_path": _remote_path(params.get("remote_path")), "protocol": params.get("protocol", "sftp"),
                      "overwrite": params.get("overwrite", False), "expected_revision": revision}
        binding_fields = ("expected_target_generation", "expected_target_config_fingerprint")
        if any(key in params for key in binding_fields):
            if not all(isinstance(params.get(key), str) and 0 < len(params[key]) <= 128 for key in binding_fields):
                raise RemoteError("invalid_params", "请同时提供确认时的设备代次和配置指纹")
            normalized.update({key: params[key] for key in binding_fields})
        if params["direction"] == "relay":
            source_binding = ("expected_source_generation", "expected_source_config_fingerprint")
            if not all(isinstance(params.get(key), str) and 0 < len(params[key]) <= 128
                       for key in (*binding_fields, *source_binding)):
                raise RemoteError("invalid_params", "请先核对两台设备的身份和文件通道")
            if normalized["protocol"] != "sftp" or normalized["overwrite"] or "upload_id" in params:
                raise RemoteError("invalid_params", "设备互传使用 SFTP，覆盖请在出现冲突后确认")
            origin = console_name(params.get("source_target"))
            if origin == target:
                raise RemoteError("invalid_params", "请选择另一台设备作为接收方")
            source_path = _remote_path(params.get("source_remote_path"))
            if _filename(PurePosixPath(source_path).name) != _filename(PurePosixPath(normalized["remote_path"]).name):
                raise RemoteError("invalid_params", "接收文件名必须和源文件名一致")
            return {**normalized, "source_target": origin, "source_remote_path": source_path,
                    **{key: params[key] for key in source_binding}}
        if _RELAY_FIELDS.intersection(params):
            raise RemoteError("invalid_params", "仅设备互传需要源设备身份")
        if params["direction"] == "upload":
            upload_id = params.get("upload_id")
            if not isinstance(upload_id, str) or not _OPAQUE.fullmatch(upload_id):
                raise RemoteError("invalid_params", "请先选择并暂存待上传文件")
            normalized["upload_id"] = upload_id
        elif "upload_id" in params or normalized["overwrite"]:
            raise RemoteError("invalid_params", "下载无需上传缓存或覆盖本机路径")
        return normalized

    async def start(self, params, *, native=False):
        params = self.normalize(params)
        fingerprint = hashlib.sha256(json.dumps(params, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if params["direction"] == "relay":
            return await self.relay.start(params, fingerprint, MAX_FILE_BYTES, native=native)
        async with self.lock:
            previous = self.request_record(params["request_id"])
            if previous:
                if previous.get("fingerprint") != fingerprint:
                    raise RemoteError("request_conflict", "该请求编号已用于不同的传输，请查询原记录")
                task = self.requests.get(previous["id"])
                if task is None:
                    return self.summary(previous)
            else:
                cache_id = params.get("upload_id", uuid.uuid4().hex)
                record = {"id": self.request_key(params["request_id"]),
                          "kind": _REQUEST_KIND, "state": "pending", "source": "developer_console",
                          **params, "fingerprint": fingerprint, "cache_id": cache_id,
                          "name": PurePosixPath(params["remote_path"]).name}
                # Persist intent before the network operation. A process exit
                # before its operation ID is attached leaves an unknown request;
                # observing that identity can never start another transfer.
                if "expected_target_generation" in params:
                    record.update(target_generation=params["expected_target_generation"],
                                  target_config_fingerprint=params["expected_target_config_fingerprint"])
                record = self.store.put(record)
                task = self.manager.launch(self.begin(record))
                self.requests[record["id"]] = task
                def finished(completed):
                    self.requests.pop(record["id"], None)
                    if not completed.cancelled():
                        completed.exception()  # Consume failures even if the browser disconnected.
                task.add_done_callback(finished)
        return await asyncio.shield(task)

    async def begin(self, request):
        cache_id = request["cache_id"]
        source = REQUEST_SOURCE.set("developer_console")
        try:
            with self.manager.config.lock:
                if self.revision() != request["expected_revision"]:
                    raise RemoteError("config_conflict", "设备配置已改变，请刷新并重新确认，未发起传输")
                if "expected_target_generation" in request:
                    self.manager.target_check_binding(request["target"], request["expected_target_generation"],
                                                      request["expected_target_config_fingerprint"])
                elif request.get("target_generation"):
                    self.manager.lifecycle.require(request["target"], request["target_generation"])
                self.manager.config.target(request["target"], "transfer")
                if request["direction"] == "upload":
                    cache = self.cached(cache_id)
                    if cache.get("direction") != "upload" or not self.cache_available(cache_id):
                        raise RemoteError("file_cache_expired", "待上传文件已清理，请重新选择文件")
                    if self.path(cache_id).stat().st_size != cache["size"]:
                        raise RemoteError("source_changed", "暂存文件已改变，请重新选择文件")
                    self.store.update(request["id"], name=cache["name"], size=cache["size"])
                else:
                    self.reserve(cache_id)
                    self.store.put({"id": "console-file-cache-" + cache_id, "kind": _CACHE_KIND,
                                    "state": "pending", "cache_id": cache_id, "direction": "download", "name": request["name"]})
                operation = await self.manager.dispatch("transfer.start", {
                    "target": request["target"], "direction": request["direction"],
                    "remote_path": request["remote_path"], "local_path": str(self.path(cache_id)),
                    "protocol": request["protocol"], "overwrite": request["overwrite"],
                    **({"max_bytes": MAX_FILE_BYTES} if request["direction"] == "download" else {}),
                })
                updated = self.store.update(request["id"], state="accepted", operation_id=operation["id"])
                self.audit("files.transfer.start", resource_id=operation["id"], target=request["target"])
            if request["direction"] == "download":
                self.manager.launch(self.release_reservation(cache_id, operation["id"]))
            return self.summary(updated)
        except asyncio.CancelledError:
            self.store.update(request["id"], state="unknown", reason="local_observation_stopped")
            self.reserved.pop(cache_id, None)
            raise
        except Exception as exc:
            error = exc.as_dict() if isinstance(exc, RemoteError) else {"code": "file_transfer_failed", "message": "未能确认传输提交，请查询原请求记录"}
            self.store.update(request["id"], state="failed" if isinstance(exc, RemoteError) else "unknown", error=error)
            self.reserved.pop(cache_id, None)
            self.audit("files.transfer.start", resource_id=request["request_id"], target=request["target"], state="failed", error_code=error["code"])
            if isinstance(exc, RemoteError):
                raise
            raise RemoteError(error["code"], error["message"]) from None
        finally:
            REQUEST_SOURCE.reset(source)

    async def release_reservation(self, cache_id, operation_id):
        try:
            while self.operation(operation_id).get("state") in _ACTIVE:
                await asyncio.sleep(0.2)
        finally:
            self.reserved.pop(cache_id, None)

    @contextlib.contextmanager
    def download(self, operation_id):
        record = self.operation(operation_id)
        owner = self.owner(operation_id)
        if not owner or owner.get("direction") != "download" or record.get("state") != "succeeded":
            raise RemoteError("download_unavailable", "只能另存已完成且有下载缓存的传输，请先核对传输状态")
        cache_id = owner["cache_id"]
        if not self.cache_available(cache_id):
            raise RemoteError("file_cache_expired", "本机下载缓存已清理，请重新发起下载")
        path = self.path(cache_id)
        self.serving[cache_id] = self.serving.get(cache_id, 0) + 1
        try:
            yield path, owner, record
        finally:
            remaining_readers = self.serving[cache_id] - 1
            if remaining_readers:
                self.serving[cache_id] = remaining_readers
            else:
                self.serving.pop(cache_id, None)

    async def content(self, request, operation_id):
        with self.download(operation_id) as (path, owner, _):
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
            with os.fdopen(os.open(path, flags), "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
                    raise RemoteError("unsafe_path", "下载缓存不是大小受限的普通文件")
                response = web.StreamResponse(headers={**CONSOLE_HEADERS, "Content-Type": "application/octet-stream",
                    "Content-Disposition": content_disposition_header("attachment", filename=owner["name"]),
                    "Content-Length": str(info.st_size)})
                await response.prepare(request)
                remaining = info.st_size
                while remaining:
                    data = stream.read(min(65536, remaining))
                    if not data:
                        raise ConnectionError("Download cache changed during response")
                    await response.write(data)
                    remaining -= len(data)
                await response.write_eof()
            self.audit("files.download.save", resource_id=operation_id, target=owner["target"])
            return response


def ensure_console_files(manager):
    """Share live reservations/readers with lifecycle and the HTTP console."""
    service = getattr(manager, "console_files", None)
    if service is None:
        service = ConsoleFiles(manager)
        manager.console_files = service
    return service


def install_files_console(app, manager):
    service = ensure_console_files(manager)

    def no_query(request):
        if request.query:
            raise RemoteError("invalid_params", "文件操作不接受额外查询参数")

    async def listing(request):
        no_query(request)
        params = await read_console_object(request, {"target", "path", "expected_target_generation",
                                                     "expected_target_config_fingerprint", "remember"})
        console_name(params.get("target"))
        revision = service.revision()
        value = await manager.dispatch("file.list", params)
        # The result belongs to the original configuration, even if it changed
        # while reading. Subsequent transfers must supply this exact revision.
        return console_result({**public_record(value), "config_revision": revision})

    async def upload(request):
        no_query(request)
        return console_result(await service.upload(request))

    async def start(request):
        no_query(request)
        return console_result(await service.start(await read_console_object(request, _FIELDS)))

    async def history(request):
        if set(request.query) - {"query", "state", "cursor", "limit"}:
            raise RemoteError("invalid_params", "Unsupported transfer history parameter")
        return console_result(service.history(console_number(request.query, "limit", 100, 1, 100), request.query.get("cursor"),
                                        request.query.get("query", ""), request.query.get("state")))

    async def request_status(request):
        no_query(request)
        record = service.request_record(request.match_info["id"])
        if record is None:
            raise RemoteError("not_found", "没有找到该传输请求；不要在结果不明时自动重复提交")
        return console_result(service.summary(record))

    async def status(request):
        no_query(request)
        return console_result(service.summary(service.operation(request.match_info["id"])))

    async def content(request):
        no_query(request)
        await read_console_object(request, set())
        return await service.content(request, request.match_info["id"])

    async def resolve_relay(request):
        no_query(request)
        body = await read_console_object(request, {"conflict_id", "action"})
        return console_result(await service.relay.resolve(request.match_info["id"], body))

    async def retry_relay(request):
        no_query(request)
        body = await read_console_object(request, {"attempt"})
        return console_result(await service.relay.retry(request.match_info["id"], body.get("attempt")))

    async def cancel_relay(request):
        no_query(request)
        await read_console_object(request, set())
        return console_result(await service.relay.cancel(request.match_info["id"]))

    async def cleanup(request):
        no_query(request)
        await read_console_object(request, set())
        async with service.lock:
            value = service.cleanup()
        service.audit("files.cache.cleanup")
        return console_result(value)

    app.router.add_post("/ui/api/files/list", listing)
    app.router.add_post("/ui/api/files/uploads", upload)
    app.router.add_post("/ui/api/files/transfers", start)
    app.router.add_get("/ui/api/files/transfers", history)
    app.router.add_get("/ui/api/files/requests/{id}", request_status)
    app.router.add_get("/ui/api/files/transfers/{id}", status)
    app.router.add_post("/ui/api/files/transfers/{id}/content", content)
    app.router.add_post("/ui/api/files/transfers/{id}/resolve", resolve_relay)
    app.router.add_post("/ui/api/files/transfers/{id}/retry", retry_relay)
    app.router.add_post("/ui/api/files/transfers/{id}/cancel", cancel_relay)
    app.router.add_post("/ui/api/files/cleanup", cleanup)

"""Managed SFTP device-to-device transfers with one durable console receipt."""

import asyncio
import contextlib
from pathlib import PurePosixPath
import re
import time
import uuid

from . import transports
from .errors import RemoteError, business_input_not_sent
from .redact import TransferReceiptRedactor, target_secrets
from .rpc_dispatch import remember_operation
from .session_identity import REQUEST_SOURCE, request_actor
from .start_requests import start_intent


class ConsoleRelay:
    def __init__(self, files):
        self.files = files
        self.manager = files.manager
        self.store = files.store

    def _connections(self, request):
        manager = self.manager
        if manager.closing or manager.maintenance:
            raise RemoteError("update_in_progress", "管理器正在结束当前工作，请稍后再传文件")
        with manager.config.lock:
            if self.files.revision() != request["expected_revision"]:
                raise RemoteError("config_conflict", "设备配置已变化，请刷新并重新核对两个位置")
            source_cfg = self._endpoint(
                request["source_target"], request["source_target_generation"], request["source_target_config_fingerprint"]
            )
            target_cfg = self._endpoint(
                request["target"], request["target_generation"], request["target_config_fingerprint"], receiving=True
            )
        return source_cfg, target_cfg

    def _endpoint(self, name, generation, fingerprint, *, receiving=False):
        try:
            binding = self.manager.target_check_binding(name, generation, fingerprint)
            if receiving:
                self.manager.testing.guard_target(name, "transfer.start")
            config = self.manager.connection_target(name, "transfer", binding)
            if not transports.file_endpoint(config)["available"]:
                raise RemoteError("unsupported", f"{name} 需要可用的 SSH 文件通道")
            return config
        except RemoteError as error:
            error.details.setdefault("target", name)
            raise

    async def start(self, params, fingerprint, limit, *, native=False):
        async with self.files.lock:
            previous = self.files.request_record(params["request_id"])
            source = REQUEST_SOURCE.get() if native else "developer_console"
            actor = request_actor() if native else request_actor({"kind": "console", "name": "控制台"})
            intent = {}
            if native:
                # The same operation must be addressable from both the direct
                # request journal and the shared file history. No await between
                # checking its ID and committing both records.
                intent, direct = start_intent(self.manager, "transfer", params["target"],
                                              params["request_id"], ["file.relay", fingerprint])
                if direct and previous and direct["id"] == previous.get("operation_id"):
                    return {**self.files.summary(direct, previous), "duplicate": True}
                if direct or previous:
                    raise RemoteError("request_conflict", "该请求编号已用于另一项传输，请查询原记录")
            if previous:
                if previous.get("source") != source or previous.get("fingerprint") != fingerprint:
                    raise RemoteError("request_conflict", "该请求编号已用于不同的传输，请查询原记录")
                return self.files.summary(previous)
            cache_id, operation_id = uuid.uuid4().hex, intent.get("id") or uuid.uuid4().hex
            name = PurePosixPath(params["source_remote_path"]).name
            request = {
                "id": self.files.request_key(params["request_id"]), "kind": "console_file_request",
                "state": "accepted", "source": source, "fingerprint": fingerprint,
                "cache_id": cache_id, "operation_id": operation_id, "name": name, **params,
                "target_generation": params["expected_target_generation"],
                "target_config_fingerprint": params["expected_target_config_fingerprint"],
                "source_target_generation": params["expected_source_generation"],
                "source_target_config_fingerprint": params["expected_source_config_fingerprint"],
            }
            configs = self._connections(request)
            self.files.reserve(cache_id)
            try:
                with self.store.db:
                    record = self.store.write_record({
                        "id": operation_id, "kind": "transfer", "direction": "relay", "state": "running",
                        "source": source, "created_by": actor, **intent,
                        "request_id": request["request_id"], "config_revision": request["expected_revision"],
                        "target": request["target"], "target_generation": request["target_generation"],
                        "source_target": request["source_target"], "source_target_generation": request["source_target_generation"],
                        "source_remote_path": request["source_remote_path"], "remote_path": request["remote_path"],
                        "progress": {"phase": "reading", "bytes_transferred": 0}, "attempt": 1,
                    })
                    request = self.store.write_record(request)
                    self.store.write_record({
                        "id": "console-file-cache-" + cache_id, "kind": "console_file_cache",
                        "state": "pending", "cache_id": cache_id, "direction": "relay", "name": name,
                    })
            except BaseException:
                self.files.reserved.pop(cache_id, None)
                raise
            remember_operation(record)
            self._launch(request, configs, limit=limit)
            self.files.audit("files.relay.start", source=source, resource_id=operation_id, target=params["target"],
                             source_target=params["source_target"])
            return self.files.summary(record, request)

    def _launch(self, request, configs, *, limit=None, decision=None):
        task = self.manager.launch(self._run(request, configs, limit, decision))
        self.files.requests[request["id"]] = task

        def finished(completed):
            for waiter in self.manager.operation_waiters.pop(request["operation_id"], ()):
                waiter.set()
            if self.files.requests.get(request["id"]) is completed:
                self.files.requests.pop(request["id"])
            self.files.reserved.pop(request["cache_id"], None)
            if completed.cancelled():
                # A cancellation before the coroutine starts skips its finally block.
                record = self.files.operation(request["operation_id"])
                if record["state"] == "running":
                    self.store.update(record["id"], state="cancelled" if record.get("cancel_requested") else "unknown",
                                      finished_at=time.time())
                    self._discard(request)
            else:
                completed.exception()

        task.add_done_callback(finished)

    def _discard(self, request):
        with contextlib.suppress(OSError, RemoteError):
            self.files.remove_cache(request["cache_id"])

    def _progress(self, operation_id, stage):
        last = (None, 0.0)

        def record(event):
            nonlocal last
            step = event.get("phase")
            phase = "verifying" if stage == "sending" and step in {"verifying", "verifying_existing", "completed"} else stage
            now = time.monotonic()
            if phase == last[0] and now - last[1] < 0.08 and step != "completed":
                return
            last = (phase, now)
            value = {key: event[key] for key in ("bytes_transferred", "total_bytes") if key in event}
            self.store.update(operation_id, progress={"phase": phase, **value})

        return record

    async def _read(self, request, cfg, path, limit):
        receipt = await transports.transfer(
            cfg, str(path), request["source_remote_path"], direction="download", protocol="sftp", max_bytes=limit,
            progress=self._progress(request["operation_id"], "reading"),
        )
        size, digest = receipt.get("bytes"), receipt.get("sha256")
        if (receipt.get("verification") != "sha256" or type(size) is not int or not 0 <= size <= limit
                or not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)):
            raise RemoteError("source_unverified", "未能确认接收的源文件，未向接收设备写入")
        return self.store.update("console-file-cache-" + request["cache_id"], state="ready", size=size, sha256=digest)

    @staticmethod
    def _renamed(path, number):
        path = PurePosixPath(path)
        suffixes = path.suffixes
        extension = "".join(suffixes[-2:]) if len(suffixes) >= 2 and suffixes[-2] == ".tar" else path.suffix
        stem = path.name[:-len(extension)] if extension else path.name
        suffix = f" ({number}){extension}"
        # Preserve a readable suffix within ordinary POSIX filename limits.
        stem = stem.encode()[:max(1, 255 - len(suffix.encode()))].decode(errors="ignore")
        return str(path.with_name(stem + suffix))

    async def _deliver(self, request, cfg, path, cache, decision):
        operation_id = request["operation_id"]
        original = request["remote_path"]
        action = (decision or {}).get("action")
        expected = (decision or {}).get("destination_sha256")
        destinations = (self._renamed(original, index) for index in range(2, 102)) if action == "keep" else (original,)
        for destination in destinations:
            self.store.update(operation_id, remote_path=destination,
                              progress={"phase": "sending", "bytes_transferred": 0, "total_bytes": cache["size"]})
            try:
                receipt = await transports.transfer(
                    cfg, str(path), destination, direction="upload", protocol="sftp",
                    conflict={"keep": "error", "overwrite": "overwrite"}.get(action, "skip-identical"),
                    progress=self._progress(operation_id, "sending"),
                    expected_source_sha256=cache["sha256"], expected_destination_sha256=expected,
                )
            except RemoteError as error:
                if action == "keep" and error.code == "already_exists":
                    continue
                raise
            if (receipt.get("verification") != "sha256" or receipt.get("sha256") != cache["sha256"]
                    or receipt.get("bytes") != cache["size"]):
                raise RemoteError("relay_verification_failed", "接收文件未通过源文件校验，请检查原传输记录",
                                  {"outcome": "unknown"})
            return {"verification": "sha256", "sha256": cache["sha256"], "bytes": cache["size"],
                    "protocol": "sftp", "skipped_files": receipt.get("skipped_files", 0)}
        raise RemoteError("relay_name_unavailable", "目录中已有太多同名文件，请选择其他目录")

    @staticmethod
    def _observed_conflict(error):
        if error.code not in {"content_conflict", "destination_changed"}:
            return None
        details = error.details
        manifest = details.get("manifest") or []
        if len(manifest) == 1:
            details = (manifest[0].get("error") or {}).get("details") or details
        digest = details.get("destination_sha256")
        if isinstance(digest, str) and re.fullmatch(r"[a-f0-9]{64}", digest):
            observed = {"destination_sha256": digest}
            size = details.get("destination_bytes")
            if type(size) is int and size >= 0:
                observed["destination_bytes"] = size
            return observed
        return None

    async def _run(self, request, configs, limit, decision):
        operation_id = request["operation_id"]
        source_cfg, target_cfg = configs
        redactor = TransferReceiptRedactor(target_secrets(source_cfg) + target_secrets(target_cfg))
        token = REQUEST_SOURCE.set(request["source"])
        writing, keep_cache = False, False
        try:
            # Guard both immutable generations before contacting either peer. Hold
            # lifetime leases for in-flight transfers so device removal cannot
            # change routes or reclaim their staging file.
            source_cfg, _ = self._connections(request)
            with (self.manager.lifecycle.activity(request["source_target"], "file.relay", "read"),
                  self.manager.lifecycle.activity(request["target"], "file.relay", "mutation")):
                path = self.files.path(request["cache_id"])
                if limit is not None:
                    cache = await self._read(request, source_cfg, path, limit)
                else:
                    cache = self._cached_source(request)
                if (not self.files.cache_available(request["cache_id"], cache)
                        or path.stat().st_size != cache["size"]):
                    raise RemoteError("source_changed", "暂存文件已改变，请重新选择源文件")
                _, target_cfg = self._connections(request)
                writing = True
                result = await self._deliver(request, target_cfg, path, cache, decision)
                self.store.update(operation_id, state="succeeded", result=result, finished_at=time.time())
        except asyncio.CancelledError:
            record = self.files.operation(operation_id)
            self.store.update(operation_id, state="cancelled" if record.get("cancel_requested") and not writing else "unknown",
                              reason="local_observation_stopped", finished_at=time.time())
            raise
        except RemoteError as error:
            error.details.setdefault("target", request["target" if writing else "source_target"])
            observed = self._observed_conflict(error) if writing else None
            if observed:
                current = self.files.operation(operation_id)
                self.store.update(operation_id, state="waiting", conflict={
                    "id": uuid.uuid4().hex, **observed, "destination_path": current["remote_path"],
                    "source_sha256": cache["sha256"], "source_bytes": cache["size"],
                    # Only a preview. Delivery checks availability again for every candidate.
                    "copy_candidate": self._renamed(request["remote_path"], 2),
                })
                keep_cache = True
            else:
                safely_unwritten = business_input_not_sent(error.as_dict())
                unknown = writing and not safely_unwritten and (
                    error.code in {"timeout", "connection_error", "connection_lost"}
                    or error.details.get("outcome") == "unknown"
                )
                extra = {}
                if writing and safely_unwritten:
                    retry = self.files.operation(operation_id)["attempt"] + 1
                    extra = {"retryable": {"attempt": retry}, "delivery_decision": decision}
                    keep_cache = True
                self.store.update(operation_id, state="unknown" if unknown else "failed",
                                  error=redactor.structured(error.as_dict()), finished_at=time.time(), **extra)
        except Exception:
            self.store.update(operation_id, state="unknown" if writing else "failed", finished_at=time.time(),
                              error={"code": "file_transfer_failed", "message": "未能确认设备间传输，请查看该记录"})
        finally:
            if not keep_cache:
                self._discard(request)
            REQUEST_SOURCE.reset(token)

    def _cached_source(self, request):
        cache_id = request["cache_id"]
        cache = self.files.cached(cache_id)
        if cache.get("state") != "ready" or not self.files.cache_available(cache_id, cache):
            raise RemoteError("file_cache_expired", "源文件暂存已清理，请重新选择文件")
        return cache

    def _records(self, operation_id):
        record = self.files.operation(operation_id)
        if record.get("direction") != "relay":
            raise RemoteError("not_found", "没有找到该设备间传输")
        request = self.files.request_record(record["request_id"])
        if not request or request.get("operation_id") != record["id"]:
            raise RemoteError("not_found", "无法确认设备间传输的原请求")
        return record, request

    def _resume(self, record, request, decision, attempt):
        configs = self._connections(request)
        cache = self._cached_source(request)
        record = self.store.update(record["id"], state="running", attempt=attempt, conflict=None, retryable=None,
                                   error=None, reason=None, finished_at=None, cancel_requested=False,
                                   delivery_decision=decision,
                                   progress={"phase": "sending", "bytes_transferred": 0, "total_bytes": cache["size"]})
        self._launch(request, configs, decision=decision)
        return self.files.summary(record, request)

    async def resolve(self, operation_id, body):
        conflict_id, action = body.get("conflict_id"), body.get("action")
        if (not isinstance(conflict_id, str) or not re.fullmatch(r"[a-f0-9]{32}", conflict_id)
                or not isinstance(action, str) or action not in {"keep", "overwrite"}):
            raise RemoteError("invalid_params", "请选择保留两份或覆盖当前同名文件")
        async with self.files.lock:
            record, request = self._records(operation_id)
            previous = record.get("delivery_decision") or {}
            if previous.get("id") == conflict_id and previous.get("action") == action:
                return self.files.summary(record, request)
            conflict = record.get("conflict") or {}
            if record["state"] != "waiting" or conflict.get("id") != conflict_id:
                raise RemoteError("relay_conflict_changed", "当前同名文件待处理状态已改变，请刷新记录")
            decision = {"id": conflict_id, "action": action}
            if action == "overwrite":
                decision["destination_sha256"] = conflict["destination_sha256"]
            return self._resume(record, request, decision, record["attempt"] + 1)

    async def retry(self, operation_id, attempt):
        if type(attempt) is not int or attempt < 2:
            raise RemoteError("invalid_params", "请提供原记录中的重试编号")
        async with self.files.lock:
            record, request = self._records(operation_id)
            if record["attempt"] >= attempt:
                return self.files.summary(record, request)
            if record["state"] != "failed" or (record.get("retryable") or {}).get("attempt") != attempt:
                raise RemoteError("relay_retry_unavailable", "当前传输结果不允许重试，请查看原记录")
            return self._resume(record, request, record.get("delivery_decision"), attempt)

    async def cancel(self, operation_id):
        async with self.files.lock:
            record, request = self._records(operation_id)
            task = self.files.requests.get(request["id"])
            if task and record["state"] == "running":
                record = self.store.update(record["id"], cancel_requested=True)
                task.cancel()
            elif record["state"] == "waiting" or (record["state"] == "failed" and record.get("retryable")):
                record = self.store.update(record["id"], state="cancelled", retryable=None, conflict=None,
                                           finished_at=time.time())
                self._discard(request)
            return self.files.summary(record, request)

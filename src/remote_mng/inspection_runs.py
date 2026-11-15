"""Durable observations of one read-only target inspection."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import hashlib
import re
from time import monotonic

from .errors import RemoteError
from .target_environment import declared_profile


STAGES = ("credentials", "connection", "environment", "helper", "helper_storage", "sftp")


def inspection_run_id(target, request_id):
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", request_id):
        raise RemoteError("invalid_request_id", "Provide a stable request ID of 1 to 128 ASCII characters")
    return "inspect-" + hashlib.sha256(f"{target}\0{request_id}".encode()).hexdigest()


def validate_directory(directory):
    if directory is not None and (not isinstance(directory, str) or not directory.startswith("/")
                                  or any(c in directory for c in "\0\r\n")):
        raise RemoteError("invalid_directory", "Inspection directory must be an absolute POSIX path")


class InspectionTiming:
    def __init__(self, changed=None):
        self.started = monotonic()
        self.finished = None
        self.stages = {name: {"name": name, "state": "pending", "elapsed_ms": None} for name in STAGES}
        self.stage_started = None
        self.changed = changed

    def snapshot(self):
        now = self.finished if self.finished is not None else monotonic()
        stages = [dict(row) for row in self.stages.values()]
        for row in stages:
            if row["state"] == "running":
                row["elapsed_ms"] = round((now - self.stage_started) * 1000)
        return {"elapsed_ms": round((now - self.started) * 1000), "stages": stages}

    def _publish(self):
        if self.changed:
            self.changed(self.snapshot())

    @contextmanager
    def measure(self, name, checks):
        """Measure actual probe work; derive the outcome from its diagnostic checks."""
        row = self.stages[name]
        first = len(checks)
        self.stage_started = monotonic()
        row["state"] = "running"
        self._publish()
        try:
            yield
        except asyncio.CancelledError:
            row["state"] = "unknown"
            raise
        except Exception:
            row["state"] = "fail"
            raise
        else:
            states = {check["state"] for check in checks[first:]}
            row["state"] = next((state for state in ("fail", "warning", "unknown", "pass") if state in states), "not_checked")
        finally:
            if row["state"] != "not_checked":
                row["elapsed_ms"] = round((monotonic() - self.stage_started) * 1000)
            self.stage_started = None
            self._publish()

    def skip(self, *names):
        for name in names:
            self.stages[name]["state"] = "not_checked"
        self._publish()

    def finish(self):
        if self.finished is None:
            self.finished = monotonic()
            for row in self.stages.values():
                if row["state"] == "pending":
                    row["state"] = "not_checked"
        return self.snapshot()


class InspectionRuns:
    def __init__(self, manager):
        self.manager = manager
        self.live = {}

    def start(self, target, request_id, directory=None, *, expected_target_generation=None,
              expected_target_config_fingerprint=None):
        validate_directory(directory)
        id = inspection_run_id(target, request_id)
        fingerprint = hashlib.sha256((directory or "").encode()).hexdigest()
        try:
            existing = self.get(id)
        except RemoteError as exc:
            if exc.code != "not_found":
                raise
        else:
            if existing["parameters_hash"] != fingerprint:
                raise RemoteError("request_conflict", "This inspection request already names a different directory")
            return existing
        manager = self.manager
        with manager.config.lock:
            binding = manager.target_check_binding(target, expected_target_generation, expected_target_config_fingerprint)
            manager.testing.guard_target(target, "target.inspect")
            declared = declared_profile(manager, binding)
        timing = InspectionTiming(lambda snapshot: manager.store.update(id, **snapshot))
        manager.store.put({"id": id, "kind": "inspection_run", "target": target, "request_id": request_id,
                           **binding, "declared_profile": declared, "parameters_hash": fingerprint,
                           "state": "running", **timing.snapshot()})
        self.live[id] = timing
        manager.launch(self._run(id, target, directory, binding, declared, timing))
        return self.get(id)

    def get(self, id):
        if not isinstance(id, str) or not re.fullmatch(r"inspect-[a-f0-9]{64}", id):
            raise RemoteError("not_found", "Unknown inspection ID")
        record = self.manager.store.get(id)
        if record["kind"] != "inspection_run":
            raise RemoteError("not_found", "Unknown inspection ID")
        try:
            binding = self.manager.target_check_binding(record["target"])
            record["binding_current"] = (all(record[k] == v for k, v in binding.items())
                                         and declared_profile(self.manager, binding) == record["declared_profile"])
        except RemoteError:
            record["binding_current"] = False
        if id in self.live:
            record.update(self.live[id].snapshot())
        elif record["state"] == "unknown":
            # Store recovery preserves the last durable checkpoints. Never extend
            # an interrupted stage's observed duration across a daemon restart.
            for row in record["stages"]:
                if row["state"] == "running":
                    row.update(state="unknown", elapsed_ms=None)
                elif row["state"] == "pending":
                    row["state"] = "not_checked"
        return record

    async def _run(self, id, target, directory, binding, declared, timing):
        from .diagnostics import inspect_target
        manager = self.manager
        try:
            with manager.remote_activity(target, "target.inspect"):
                manager.testing.guard_target(target, "target.inspect")
                report = await inspect_target(manager, target, directory, timing=timing,
                                              expected_binding=binding, expected_profile=declared)
            manager.store.update(id, state="succeeded", result=report, **timing.finish())
        except asyncio.CancelledError:
            manager.store.update(id, state="unknown", reason="local_observation_stopped", **timing.finish())
            raise
        except Exception as exc:
            code = exc.code if isinstance(exc, RemoteError) else "inspection_failed"
            manager.store.update(id, state="failed", error={"code": code, "message": "Target inspection did not finish"},
                                 **timing.finish())
        finally:
            self.live.pop(id, None)

"""Durable observations of one read-only target inspection."""
from __future__ import annotations

import asyncio
import hashlib
import re

from .diagnostics import InspectionTiming, inspect_target, validate_directory
from .errors import RemoteError
from .target_environment import declared_profile


def inspection_run_id(target, request_id):
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", request_id):
        raise RemoteError("invalid_request_id", "Provide a stable request ID of 1 to 128 ASCII characters")
    return "inspect-" + hashlib.sha256(f"{target}\0{request_id}".encode()).hexdigest()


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
        manager = self.manager
        try:
            with manager.lifecycle.activity(target, "target.inspect"):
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

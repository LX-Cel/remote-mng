"""Small scoped host interface. No caller-supplied RPC, arbitrary file reads or control tokens."""
from __future__ import annotations

import asyncio
import re

from ..errors import RemoteError
from ..redact import public_update
from .contract import arguments, encode, keys, require, validate


def select(row, *fields):
    return {key: row[key] for key in fields if key in row}


def valid_context(value):
    keys(value, {"target", "session_id", "task_id", "operation_id",
                 "target_generation", "target_config_fingerprint"})
    require(all(isinstance(item, str) and 0 < len(item) <= 256 and item.isprintable()
                for item in value.values()), "Use explicit context IDs")
    require("target" in value or not {"target_generation", "target_config_fingerprint"} & value.keys())
    return dict(value)


def bind(manager, context):
    scope = valid_context(context)
    if "session_id" in scope:
        session = manager.session_get(scope["session_id"])
        if scope.setdefault("target", session["target"]) != session["target"]:
            raise RemoteError("task_target_mismatch", "The terminal belongs to another device")
        for prop in ("target_generation", "target_config_fingerprint"):
            if session.get(prop) and scope.setdefault(prop, session[prop]) != session[prop]:
                raise RemoteError("target_binding_changed", "The terminal belongs to a different device binding")
    target = scope.get("target")
    if target:
        scope.update(manager.target_check_binding(target, scope.get("target_generation"),
                                                  scope.get("target_config_fingerprint")))
    return scope


class Access:
    def __init__(self, manager, action, context, settings, approval=None):
        self.manager = manager
        self.context = context
        self.settings = settings
        self.permissions = action["permissions"]
        self.reads = {}
        self.approval = approval

    async def guard(self):
        if self.approval:
            await asyncio.to_thread(self.approval)
        if self.manager and "target" in self.context:
            bind(self.manager, self.context)

    async def read(self, permission):
        if permission not in self.permissions or not isinstance(permission, str):
            raise RemoteError("extension_permission", "This capability does not have the requested permission")
        await self.guard()
        if permission not in self.reads:
            value = public_update(await self._read(permission))
            encode(value, 192 * 1024)
            self.reads[permission] = value
        return self.reads[permission]

    async def _read(self, permission):
        ctx = self.context
        if permission == "settings.read":
            return self.settings
        manager = self.manager
        if manager is None:
            raise RemoteError("extension_context", "No manager is available in development mode")
        if permission == "target.read" and "target" in ctx:
            target = manager.config.target(ctx["target"])
            return {"name": ctx["target"], **select(target, "protocol", "host", "port", "encoding", "shell")}
        if permission == "session.output.read" and "session_id" in ctx:
            session = ctx["session_id"]
            # The manager's redacted log is authoritative. Never expose raw PTY or input history.
            offset = max(0, manager.store.size(session) - 24576)
            result = manager.session_read(session, offset=offset, limit=24576)
            result["incomplete"] = bool(offset or result["gap"] or result["truncated"] or result["log_truncated"])
            return result
        if permission == "task.read" and "task_id" in ctx:
            item = await manager.taskbook.get(ctx["task_id"], limit=1)
            self._same_target(item)
            return select(item, "id", "state", "title", "target", "created_at", "finished_at")
        if permission in {"file.metadata.read", "evidence.read"} and "operation_id" in ctx:
            operation = manager.store.get(ctx["operation_id"])
            self._same_target(operation)
            result = operation.get("result")
            if isinstance(result, dict):
                operation = {**operation, **select(result, "sha256", "bytes", "size", "protocol", "exit_code")}
            if permission == "file.metadata.read":
                require(operation["kind"] == "transfer", "Select a file transfer receipt")
                if operation.get("state") == "succeeded" and "bytes" in operation:
                    operation.setdefault("size", operation["bytes"])
                return select(operation, "id", "direction", "state", "size", "bytes", "sha256", "protocol")
            return select(operation, "id", "kind", "state", "target", "exit_code", "created_at",
                          "started_at", "finished_at", "sha256", "bytes")
        raise RemoteError("extension_context", "Select the required device, terminal, task or receipt")

    def _same_target(self, record):
        for key in ("target", "target_generation", "target_config_fingerprint"):
            if key in self.context and record.get(key) and record[key] != self.context[key]:
                raise RemoteError("task_target_mismatch", "Evidence belongs to another device")


async def render(mapping, data, access):
    """Declarative results are plain data with exact field references, never expressions."""
    if isinstance(mapping, dict):
        return {key: await render(item, data, access) for key, item in mapping.items()}
    if isinstance(mapping, list):
        return [await render(item, data, access) for item in mapping]
    if isinstance(mapping, str) and mapping.startswith("$"):
        match = re.fullmatch(r"\$(input|context|read\[([a-z.]+)\])(?:\.([A-Za-z][A-Za-z0-9_]*))?", mapping)
        require(match, "Invalid data reference")
        source, permission, field = match.groups()
        value = await access.read(permission) if permission else data if source == "input" else access.context
        if field:
            require(field in value, "Referenced field is missing")
            value = value[field]
        return value
    return mapping


async def execute(workers, package, action, data, access, progress, event=None):
    data = arguments(data, action["input"])
    await access.guard()
    if package.spec["runtime"]["type"] == "declarative":
        result = await render(action["result"], data, access)
    else:
        payload = {"action": action["id"], "input": data, "context": access.context, "event": event}
        result = await workers.call(package, payload, access.read, progress)
    await access.guard()
    encode(result, 192 * 1024)
    validate(result, action["output"], "output")
    if "device.adapters" in action["contributions"]:
        from ..config import Target
        try:
            require("protocol" in result and not any(c.isspace() for c in result["host"]))
            Target.model_validate(result, strict=True)
        except (ValueError, KeyError, TypeError):
            raise RemoteError("invalid_extension_data", "Invalid proposed endpoint") from None
    return public_update(result)

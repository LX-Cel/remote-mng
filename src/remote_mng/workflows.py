"""Shared workflow entry points for the local CLI, console and MCP."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from enum import Enum

from .errors import RemoteError


class WorkflowAccess(Enum):
    MUTATION = "mutation"
    READ = "read"
    READ_DURING_UPDATE = "read_during_update"


@dataclass(frozen=True)
class WorkflowAction:
    required: tuple[str, ...] = ()
    optional: tuple[str, ...] = ()
    access: WorkflowAccess = WorkflowAccess.MUTATION

    @property
    def read_only(self):
        return self.access is not WorkflowAccess.MUTATION


# During update maintenance, only listing and receipt reads remain available.
WORKFLOW_ACTIONS = {
    "list": WorkflowAction(optional=("offset", "limit", "summary", "query"), access=WorkflowAccess.READ_DURING_UPDATE),
    "get": WorkflowAction(("id",), access=WorkflowAccess.READ_DURING_UPDATE),
    "save": WorkflowAction(("definition",), ("id", "revision", "request_id")),
    "bind": WorkflowAction(("id", "bindings", "revision"), ("request_id", "expected_target_generations")),
    "delete": WorkflowAction(("id", "revision", "request_id")),
    "export": WorkflowAction(("id", "revision"), ("scripts", "workspace_role"), WorkflowAccess.READ),
    "import-preview": WorkflowAction(("content_b64",), access=WorkflowAccess.READ),
    "import": WorkflowAction(("content_b64", "sha256", "request_id")),
    "run": WorkflowAction(("id", "revision", "request_id")),
    "preflight": WorkflowAction(("id", "revision"), access=WorkflowAccess.READ),
    "request-get": WorkflowAction(("id", "request_id"), access=WorkflowAccess.READ_DURING_UPDATE),
    "runs": WorkflowAction(optional=("id", "limit", "offset"), access=WorkflowAccess.READ_DURING_UPDATE),
    "status": WorkflowAction(("run_id",), access=WorkflowAccess.READ_DURING_UPDATE),
    "approve": WorkflowAction(("run_id", "step_id")),
    "select-file": WorkflowAction(("run_id", "step_id", "path", "expected_request_id")),
    "resolve-conflict": WorkflowAction(("run_id", "step_id", "expected_request_id", "conflict_id", "decision")),
    "retry": WorkflowAction(("run_id", "step_id", "expected_request_id")),
    "stop": WorkflowAction(("run_id",)),
}


class Workflows:
    def __init__(self, manager):
        from .workflow_runner import WorkflowRunner
        from .workflow_library import WorkflowLibrary
        self.manager = manager
        # Activity discovery can be the first request after a restart. Reconcile
        # interrupted runs before serving any read-only view of their state.
        self.library = WorkflowLibrary(manager.config.home)
        self.runner = WorkflowRunner(manager)

    def update_blockers(self):
        return self.runner.update_blockers()

    def pending_decisions(self):
        return self.runner.pending_decisions()

    def resume_file_selections(self):
        self.runner.resume_file_selections()

    def prepare_update_shutdown(self, update_id):
        return self.runner.prepare_update_shutdown(update_id)

    def update_shutdown_status(self, run_id):
        run = self.runner.get(run_id)
        return {"state": run["state"], "reason": run.get("reason")}

    def target_blockers(self, name, generation):
        return self.runner.target_blockers(name, generation)

    async def close(self):
        await self.runner.close()

    async def call(self, action, params):
        spec = WORKFLOW_ACTIONS.get(action)
        if spec is None:
            raise RemoteError("unknown_method", "Unknown workflow action")
        if set(spec.required) - params.keys() or params.keys() - set(spec.required + spec.optional):
            raise RemoteError("invalid_params", "工作流参数不完整或包含未知字段。", {"action": action})
        for field in ("id", "run_id", "step_id", "request_id", "expected_request_id", "conflict_id"):
            if field in params and (not isinstance(params[field], str) or not 1 <= len(params[field]) <= 160):
                raise RemoteError("invalid_params", "工作流标识无效。", {"field": field})
        if "revision" in params and (type(params["revision"]) is not int or params["revision"] < 1):
            raise RemoteError("invalid_params", "请重新读取工作流的版本。")
        if action == "status":
            return self.runner.get(params["run_id"])
        if action == "request-get":
            return self.runner.request_get(params["id"], params["request_id"])
        if action == "runs":
            return self.runner.list(params.get("id"), params.get("limit", 100), params.get("offset", 0))
        if action == "approve":
            return await self.runner.approve(params["run_id"], params["step_id"])
        if action == "select-file":
            return await self.runner.select_file(**params)
        if action == "resolve-conflict":
            return await self.runner.resolve_conflict(**params)
        if action == "retry":
            return await self.runner.retry(**params)
        if action == "stop":
            return await self.runner.stop(params["run_id"])
        if action == "run":
            return await self._run(**params)
        if action == "preflight":
            record = await self._reviewed(params["id"], params["revision"])
            return self.runner.preflight(record)
        if action == "bind":
            return await self._bind(**params)
        methods = {
            "list": self.library.list, "get": self.library.get, "save": self.library.save,
            "delete": self.library.delete, "export": self.library.export, "import-preview": self.library.preview_import,
            "import": self.library.import_copy,
        }
        return await asyncio.to_thread(methods[action], **params)

    async def _bind(self, id, bindings, revision, request_id=None, expected_target_generations=None):
        if not isinstance(bindings, dict):
            raise RemoteError("invalid_params", "请按角色指定要使用的设备和项目目录。")
        record = await asyncio.to_thread(self.library.get, id)
        expected = {} if expected_target_generations is None else expected_target_generations
        if not isinstance(expected, dict):
            raise RemoteError("invalid_params", "设备身份必须与选定的角色对应。")
        generations = {}
        for role in record["definition"]["roles"]:
            alias = bindings.get(role["key"])
            if role["kind"] == "device" and alias not in (None, ""):
                if not isinstance(alias, str):
                    raise RemoteError("invalid_params", "请选择已配置的设备。")
                key = role["key"]
                generation = self.manager.lifecycle.current(alias)
                reviewed = expected.get(key)
                if key not in expected and record["bindings"].get(key) == alias:
                    reviewed = record["binding_generations"].get(key)
                if (key in expected or reviewed is not None) and reviewed != generation:
                    raise RemoteError("target_binding_changed", "设备身份已变化，请核对当前设备后重新绑定。",
                                      {"role": key, "target": alias})
                generations[key] = generation
        if not expected.keys() <= generations.keys():
            raise RemoteError("invalid_params", "核对的设备身份与此次选择不一致。")
        return await asyncio.to_thread(self.library.bind, id, bindings, revision,
                                       target_generations=generations, request_id=request_id)

    async def _reviewed(self, id, revision):
        record = await asyncio.to_thread(self.library.get, id)
        if record["revision"] != revision:
            raise RemoteError("workflow_conflict", "工作流或设备绑定已变更，请重新查看后再运行。")
        return record

    async def _run(self, id, revision, request_id):
        try:
            prior = self.runner.request_get(id, request_id)
        except RemoteError as exc:
            if exc.code != "workflow_run_not_found":
                raise
        else:
            if prior["revision"] != revision:
                raise RemoteError("request_conflict", "这个请求编号已用于另一版工作流。")
            return prior
        record = await self._reviewed(id, revision)
        attachments = await asyncio.to_thread(self.library.attachments, id, revision)
        return await self.runner.start(id, record["definition"], record["bindings"], attachments,
                                       request_id, revision, target_generations=record["binding_generations"],
                                       require_library_revision=True)

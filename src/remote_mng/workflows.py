"""Shared workflow entry points for the local CLI, console and MCP."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from enum import Enum
import hashlib
import json

from .errors import RemoteError
from .workflow_definition import role_requirements, validate_draft
from .workflow_environments import WorkflowEnvironments
from .workflow_run_config import edited_definition, normalize_settings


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
    "groups": WorkflowAction(access=WorkflowAccess.READ_DURING_UPDATE),
    "group-create": WorkflowAction(("name", "expected_revision", "request_id"), ("workflow_id",)),
    "group-rename": WorkflowAction(("group_id", "name", "expected_revision", "request_id")),
    "group-move": WorkflowAction(("workflow_id", "group_id", "expected_revision", "request_id")),
    "group-dissolve": WorkflowAction(("group_id", "expected_revision", "request_id")),
    "environments": WorkflowAction(("id",), access=WorkflowAccess.READ_DURING_UPDATE),
    "environment-resolve": WorkflowAction(("id", "revision", "environment_id"), ("review_only",), WorkflowAccess.READ),
    "environment-save": WorkflowAction(("id", "revision", "environment_revision", "name", "run_settings", "request_id"),
                                       ("make_default",)),
    "environment-default": WorkflowAction(("id", "revision", "environment_revision", "environment_id", "request_id")),
    "environment-delete": WorkflowAction(("id", "revision", "environment_revision", "environment_id", "request_id")),
    "change-get": WorkflowAction(("request_id",), ("scope",), WorkflowAccess.READ_DURING_UPDATE),
    "validate": WorkflowAction(("definition",), access=WorkflowAccess.READ),
    "save": WorkflowAction(("definition",), ("id", "revision", "request_id", "bindings", "expected_target_generations")),
    "bind": WorkflowAction(("id", "bindings", "revision"), ("request_id", "expected_target_generations")),
    "delete": WorkflowAction(("id", "revision", "request_id")),
    "export": WorkflowAction(("id", "revision"), ("scripts", "workspace_role"), WorkflowAccess.READ),
    "import-preview": WorkflowAction(("content_b64",), access=WorkflowAccess.READ),
    "import": WorkflowAction(("content_b64", "sha256", "request_id")),
    "run": WorkflowAction(("id", "revision", "request_id"), ("run_settings", "review_token", "environment_id", "repeat_from")),
    "preflight": WorkflowAction(("id", "revision"), ("run_settings", "environment_id"), WorkflowAccess.READ),
    "run-config": WorkflowAction(("id", "revision"), ("run_settings", "environment_id"), WorkflowAccess.READ),
    "request-get": WorkflowAction(("id", "request_id"), access=WorkflowAccess.READ_DURING_UPDATE),
    "runs": WorkflowAction(optional=("id", "limit", "offset"), access=WorkflowAccess.READ_DURING_UPDATE),
    "status": WorkflowAction(("run_id",), access=WorkflowAccess.READ_DURING_UPDATE),
    "approve": WorkflowAction(("run_id", "step_id"), ("test_run_id",)),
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
        self.environments = WorkflowEnvironments(self)

    def device_choices(self, settings, *, only=None):
        """Static choices for task editors. Preflight and dispatch still check live permissions and locks."""
        from .testing_models import runnable_targets
        from .transports import file_endpoint
        managed = self.manager.testing.managed_targets(settings)
        tests = {}
        for test, candidates in runnable_targets(settings, only=only).items():
            for target in candidates:
                tests.setdefault(target, []).append(test)
        targets = settings.get("targets", {})
        options = {}
        for name in ([only] if only is not None else targets):
            cfg = targets[name]
            allowed = cfg.get("allowed_actions")
            choices = [] if name in managed else [
                action for action in ("exec", "job", "session") if allowed is None or action in allowed]
            if file_endpoint(cfg)["available"]:
                choices.append("download")
                if name not in managed:
                    choices.append("upload")
            if name in tests:
                choices.append("test")
            options[name] = {"workflow_actions": choices, "runnable_tests": sorted(tests.get(name, []))}
        return options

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
        result = await self._dispatch(action, params)
        if action in {"get", "save", "bind", "import"} and result.get("definition"):
            result = {**result, **role_requirements(result["definition"])}
        # Presentation metadata never participates in signed reviews, saved
        # bindings or the idempotency comparison of an original receipt.
        if action in {"get", "save", "bind", "preflight", "run-config", "status", "run", "request-get",
                      "approve", "resolve", "retry", "stop", "select-file", "environment-resolve"}:
            settings = result if action == "run-config" else result.get("run_settings") or {}
            generations = settings.get("expected_target_generations") or result.get("binding_generations") or {}
            if generations:
                names = self.manager.lifecycle.names.labels()
                labels = {role: names[gen] for role, gen in generations.items() if gen in names}
                if labels:
                    return {**result, "device_display_names": labels}
        return result

    async def _dispatch(self, action, params):
        spec = WORKFLOW_ACTIONS.get(action)
        if spec is None:
            raise RemoteError("unknown_method", "Unknown workflow action")
        if set(spec.required) - params.keys() or params.keys() - set(spec.required + spec.optional):
            raise RemoteError("invalid_params", "工作流参数不完整或包含未知字段。", {"action": action})
        for field in ("id", "workflow_id", "run_id", "step_id", "request_id", "expected_request_id", "conflict_id", "test_run_id", "repeat_from"):
            if field in params and (not isinstance(params[field], str) or not 1 <= len(params[field]) <= 160):
                raise RemoteError("invalid_params", "工作流标识无效。", {"field": field})
        if "revision" in params and (type(params["revision"]) is not int or params["revision"] < 1):
            raise RemoteError("invalid_params", "请重新读取工作流的版本。")
        if "environment_id" in params and action != "environment-default":
            if not isinstance(params["environment_id"], str) or not 1 <= len(params["environment_id"]) <= 160:
                raise RemoteError("invalid_params", "请选择有效的运行环境。")
            if "run_settings" in params:
                raise RemoteError("invalid_params", "请选择运行环境或本次运行配置，两者不能同时指定。")
        if action == "environments":
            return await asyncio.to_thread(self.environments.listing, **params)
        if action == "environment-resolve":
            return await self.environments.resolve(**params)
        if action in {"environment-save", "environment-default", "environment-delete"}:
            return await self.environments.mutate(action, params)
        if action == "validate":
            definition = validate_draft(params["definition"])
            return {"valid": True, "name": definition["name"], "step_count": len(definition["steps"]),
                    "role_count": len(definition["roles"]), "requires": definition["requires"]}
        if action == "status":
            return self.runner.get(params["run_id"])
        if action == "request-get":
            return self.runner.request_get(params["id"], params["request_id"])
        if action == "runs":
            return self.runner.list(params.get("id"), params.get("limit", 100), params.get("offset", 0))
        if action == "approve":
            if "test_run_id" in params:
                return await self.runner.apply_test_result(**params)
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
        if action in {"preflight", "run-config"}:
            record = await self._reviewed(params["id"], params["revision"])
            if "environment_id" in params:
                params = await self.environments.resolve(**params)
            settings = normalize_settings(params.get("run_settings"))
            record, config = self._run_config(record, settings)
            if action == "run-config":
                return config
            self._check_run_config(config)
            scripts = None
            if record["definition"]["requires"]:
                from .board_project import script_hashes
                attachments = await asyncio.to_thread(self.library.attachments, record["id"], record["revision"])
                scripts = await asyncio.to_thread(script_hashes, record["definition"], record["bindings"], attachments)
            return self.runner.preflight(record, scripts, saved_locations=not settings and not params.get("environment_id"))
        if action == "bind":
            return await self._bind(**params)
        if action == "save" and ("bindings" in params or "expected_target_generations" in params):
            if params.get("id") is not None or params.get("revision") is not None:
                raise RemoteError("invalid_params", "仅新建任务时可以一并保存运行位置。")
            definition = validate_draft(params["definition"])
            bindings = params.get("bindings")
            record = {"definition": definition, "bindings": {}, "binding_generations": {}}
            generations = self._binding_generations(record, bindings, params.get("expected_target_generations"))
            return await asyncio.to_thread(self.library.save, params["definition"], request_id=params.get("request_id"),
                                           initial_bindings=bindings, initial_generations=generations)
        if action == "list":
            # Read the immutable name snapshot on the manager thread. The workflow
            # library is allowed to open only its own database on the worker.
            titles = self.manager.lifecycle.names.labels() if params.get("summary") or params.get("query") else None
            return await asyncio.to_thread(self.library.list, **params, display_names=titles)
        methods = {
            "change-get": self.library.change_get,
            "get": self.library.get, "save": self.library.save,
            "groups": self.library.groups, "group-create": self.library.group_create,
            "group-rename": self.library.group_rename, "group-move": self.library.group_move,
            "group-dissolve": self.library.group_dissolve,
            "delete": self.library.delete, "export": self.library.export, "import-preview": self.library.preview_import,
            "import": self.library.import_copy,
        }
        return await asyncio.to_thread(methods[action], **params)

    async def _bind(self, id, bindings, revision, request_id=None, expected_target_generations=None):
        record = await asyncio.to_thread(self.library.get, id)
        generations = self._binding_generations(record, bindings, expected_target_generations)
        return await asyncio.to_thread(self.library.bind, id, bindings, revision,
                                       target_generations=generations, request_id=request_id)

    def _binding_generations(self, record, bindings, expected_target_generations):
        if not isinstance(bindings, dict):
            raise RemoteError("invalid_params", "请按角色指定要使用的设备和项目目录。")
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
        return generations

    async def _reviewed(self, id, revision):
        record = await asyncio.to_thread(self.library.get, id)
        if record["revision"] != revision:
            raise RemoteError("workflow_conflict", "工作流或设备绑定已变更，请重新查看后再运行。")
        return record

    def _run_config(self, record, settings):
        old_bindings = record["bindings"]
        chosen = settings.get("bindings", {})
        generations = dict(record["binding_generations"])
        expected = settings.get("expected_target_generations", {})
        device_roles = {role["key"] for role in record["definition"]["roles"] if role["kind"] == "device"}
        if expected.keys() - device_roles:
            raise RemoteError("invalid_params", "设备身份必须与选定的设备角色对应。")
        changed = {}
        for role in sorted(device_roles):
            alias = chosen.get(role, old_bindings.get(role))
            if alias is not None and alias != old_bindings.get(role):
                identity = self.manager.target_check_binding(alias, reconcile=False)
                changed[role] = identity
                generations[role] = identity["target_generation"]
            if role in expected and expected[role] != generations.get(role):
                raise RemoteError("target_binding_changed", "选定设备的身份已变化，请重新核对本次运行。",
                                  {"role": role, "target": alias})
        remembered = self.runner.remembered_paths(record["id"], record["revision"], changed)
        definition, config = edited_definition(record, settings, remembered)
        config["expected_target_generations"] = generations
        return {**record, "definition": definition, "bindings": config["bindings"],
                "binding_generations": generations}, config

    @staticmethod
    def _check_run_config(config):
        if config["missing_roles"]:
            raise RemoteError("workflow_binding_required", "请选择本次运行的设备和项目目录。",
                              {"missing_roles": config["missing_roles"]})
        if config["missing_paths"]:
            raise RemoteError("workflow_run_paths_required", "请选择本次运行需要使用的路径。",
                              {"missing_paths": config["missing_paths"]})

    async def _run(self, id, revision, request_id, run_settings=None, review_token=None, environment_id=None,
                   repeat_from=None):
        settings = normalize_settings(run_settings)
        if repeat_from and (settings or environment_id or review_token is not None):
            raise RemoteError("invalid_params", "再次运行只能沿用已核对的原始位置。")
        # A named environment is immutable. Recover replies by ID even if it was subsequently removed.
        selection = {"environment_id": environment_id} if environment_id else settings
        if repeat_from:
            selection = {"repeat_from": repeat_from}
        intent = hashlib.sha256(json.dumps(selection, sort_keys=True).encode()).hexdigest() if selection else None
        try:
            return self.runner.request_get(id, request_id, revision=revision, settings_intent=intent)
        except RemoteError as exc:
            if exc.code != "workflow_run_not_found":
                raise
        if selection and not review_token and not repeat_from:
            raise RemoteError("workflow_review_required", "请先核对本次运行的设备和路径。")
        if review_token is not None and (
            not isinstance(review_token, str) or len(review_token) != 64
            or any(c not in "0123456789abcdef" for c in review_token)
        ):
            raise RemoteError("invalid_params", "请提供预检返回的核对标识。")
        record = await self._reviewed(id, revision)
        attachments = await asyncio.to_thread(self.library.attachments, id, revision)
        if environment_id:
            try:
                selected = await self.environments.resolve(id, revision, environment_id)
            except RemoteError as exc:
                # A stale or deleted environment after review cannot have started this new run.
                raise RemoteError(exc.code, exc.message, {**exc.details, "business_input": "not_sent"}) from exc
            settings = normalize_settings(selected["run_settings"])
        record, config = self._run_config(record, settings)
        self._check_run_config(config)
        return await self.runner.start(id, record["definition"], record["bindings"], attachments,
                                       request_id, revision, target_generations=record["binding_generations"],
                                       require_library_revision=True, review_token=review_token,
                                       settings_intent=intent, repeat_from=repeat_from)

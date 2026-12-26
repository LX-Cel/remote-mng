"""Board orchestration over the existing, durable workflow and TI engines."""
from __future__ import annotations

import asyncio
from contextvars import ContextVar
import hashlib
import json
from pathlib import Path

from .board_project import BoardProjects, digest, reject, script_hashes, validate_chain
from .errors import RemoteError
from .rpc_dispatch import call_handler
from .workflow_files import local_environment_path
from .workflow_package import open_project_file
from .workflow_run_config import edited_definition, normalize_settings
from .workbench import report


CURRENT_RUN = ContextVar("board_run", default=None)


def _locks(manager, context):
    """Aliases of a channel share a lock, as do named test resources."""
    locks = set()
    for key, role in context["devices"].items():
        locks.add("device:" + role["target_generation"])
        locks.update("test:" + digest(resource) for resource in manager.testing._resources(context["bindings"][key]))
    for key, identity in context["workspaces"].items():
        if any(step["role"] == key and step["kind"] in {"local", "transfer"}
               for step in context["definition"]["steps"]):
            locks.add("workspace:" + digest(identity))
    for row in context.get("tests", {}).values():
        locks.update("test:" + digest(resource) for resource in row.get("resources", []))
    return sorted(locks)


def guard_handoff(manager, context):
    targets = {context["bindings"][key] for key in context["devices"]}
    resources = None
    for sid, session in manager.sessions.items():
        if not (session.developer_hold or session.handoff.get("state") == "held"
                or (session.handoff.get("state") == "returned" and not session.handoff.get("acknowledged_at"))):
            continue
        record = manager.store.get(sid)
        if record["state"] != "open":
            continue
        if resources is None:
            resources = {key for target in targets for key in manager.testing._resources(target)}
        if resources.intersection(manager.testing._resources(record["target"])):
            reject("developer_control", "请等待开发者归还并核对交接记录。", session_id=sid,
                   next="session wait-return")


def reserve(runner, context, verification, *, skip=None):
    # Called under the runner's start lock immediately before insertion. Running
    # and waiting rows survive the caller. Unknown dispatch stays fenced.
    rows = runner.db.execute("""SELECT id,state,context FROM workflow_runs
                              WHERE state IN ('running','waiting','unknown')""")
    held = []
    for rid, state, raw in rows:
        if rid == skip:
            continue
        other = json.loads(raw)
        meta = other.get("verification")
        if (not meta and (not verification or state == "unknown")) or (meta and meta.get("released")):
            continue
        held.append((rid, state, other, meta))
    if not verification and not held:
        return
    locks = _locks(runner.manager, context)
    for rid, state, other, meta in held:
        occupied = meta["locks"] if meta else _locks(runner.manager, other)
        if set(occupied).intersection(locks):
            reject("board_busy", "同一设备或测试资源已有未结束的运行，请先查看原记录。",
                   run_id=rid, state=state, next="verify resume")
    if verification:
        guard_handoff(runner.manager, context)
        # Direct tests can enter the queue while preflight hashes artifacts
        # or stages scripts. Account for queued work as well as held claims.
        # Submission checks the reciprocal fence in this same event loop.
        testing = runner.manager.testing
        for tid in testing._active_run_ids():
            if any("test:" + digest(resource) in locks for resource in testing._get(tid)["resources"]):
                reject("test_resource_busy", "测试已排队或占用设备，请先查询原测试。", runs=[tid], next="test get")
        if verification.get("released"):
            reject("reservation_released", "已人工解除占用的验证不能继续执行。")
        context["verification"] = {**verification, "locks": locks}


def _artifact(root, source):
    path = local_environment_path(root, source)
    if not path.is_relative_to(root):
        reject("artifact_outside_project", "包必须位于已核对的项目目录内。")
    with open_project_file(path, portable=False) as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _selection(params):
    allowed = {"project", "suite", "target", "artifact", "workflow", "environment", "mode"}
    if not isinstance(params, dict) or params.keys() - allowed or any(
            not isinstance(v, str) or not v or len(v) > 4096 for v in params.values()):
        reject("invalid_params", "请检查验证选择参数。")
    if ("workflow" in params and {"suite", "target"}.intersection(params)
            or "workflow" not in params and "environment" in params):
        reject("invalid_params", "请选择项目板卡或现有工作流环境。")
    return params


class BoardVerification:
    def __init__(self, manager):
        self.manager = manager
        self.projects = BoardProjects(manager)
        self.flows = manager.workflows
        self.runner = self.flows.runner
        self.lock = asyncio.Lock()
        from .board_batch import BoardBatches
        self.batches = BoardBatches(self)

    def guard_write(self, resources):
        """Preserve normal read access and the developer's control of a live terminal."""
        rows = self.runner.db.execute("""SELECT id,json_extract(context,'$.verification.locks')
            FROM workflow_runs WHERE state IN ('running','waiting','unknown')
            AND json_extract(context,'$.verification.locks') IS NOT NULL
            AND json_extract(context,'$.verification.released') IS NULL""")
        keys = None
        for rid, locks in rows:
            if rid == CURRENT_RUN.get():
                continue
            if keys is None:
                keys = {"test:" + digest(resource) for resource in resources}
            if keys.intersection(json.loads(locks)):
                reject("board_busy", "该资源正在执行上板验证，请先查询原运行。", run_id=rid, next="verify resume")

    async def call(self, method, params):
        handler = {
            "project.context": self.projects.context, "project.bind": self.projects.bind,
            "verify.preflight": self.preflight, "verify.start": self.submit, "verify.lookup": self.lookup,
            "verify.batch": self.batches.start, "verify.batch.preview": self.batches.preview,
            "verify.recipe": self.recipe, "verify.release": self.release,
        }.get(method)
        if handler is None:
            raise RemoteError("unknown_method", "未知验证操作。")
        return await call_handler(method, handler, params)

    async def _workflow(self, workflow, environment):
        flow = await self.flows.call("get", {"id": workflow})
        listing = await self.flows.call("environments", {"id": workflow})
        selected = environment or listing["default_environment_id"]
        source = "explicit" if environment else "default" if selected else "bindings"
        attachments = await asyncio.to_thread(self.flows.library.attachments, workflow, flow["revision"])
        if selected:
            saved = await self.flows.environments.resolve(workflow, flow["revision"], selected)
            flow, config = self.flows._run_config(flow, normalize_settings(saved["run_settings"]))
            self.flows._check_run_config(config)
        scripts = await asyncio.to_thread(script_hashes, flow["definition"], flow["bindings"], attachments)
        return flow, {"source": source, "environment_id": selected, "scripts": scripts}, attachments

    async def _plan(self, selection):
        try:
            return await self._prepare(selection)
        except RemoteError as exc:
            raise RemoteError(exc.code, exc.message, {**exc.details, "business_input": "not_sent"}) from exc

    async def _prepare(self, selection):
        options = _selection(selection)
        if "workflow" in options:
            record, meta, attachments = await self._workflow(options["workflow"], options.get("environment"))
        else:
            record, meta, attachments = await self.projects.select(
                options.get("project"), options.get("suite"), options.get("target"))
        mode = options.get("mode", "verify")
        validate_chain(record["definition"], mode)
        meta["mode"] = mode
        local = {r["key"] for r in record["definition"]["roles"] if r["kind"] == "workspace"}

        def workspace(step):
            return step.get("from_role") or step.get("workspace")

        inputs = [s for s in record["definition"]["steps"] if s["kind"] == "transfer"
                  and workspace(s) in local and "{{" not in s["source"] and s["source"] not in attachments]
        if "artifact" in options:
            if len(inputs) != 1:
                reject("artifact_selection_required", "只有明确声明单一本地输入包的方案可以替换包。")
            step = inputs[0]
            if workspace(step) not in record["bindings"]:
                reject("workflow_binding_required", "请先核对输入包所在的项目目录。", next="project bind")
            root = Path(record["bindings"][workspace(step)])
            source = local_environment_path(root, options["artifact"])
            if source.name != Path(step["source"]).name or not source.is_relative_to(root):
                reject("artifact_mismatch", "包名必须匹配加载步骤，且文件须位于已绑定项目内。")
            settings = normalize_settings({"paths": {step["id"]: {"source": source.relative_to(root).as_posix()}}})
            updated, config = edited_definition(record, settings, {})
            self.flows._check_run_config(config)
            record = {**record, "definition": updated}
            inputs = [next(s for s in updated["steps"] if s["id"] == step["id"])]
        preview = self.runner.preflight(record)
        tests = [row["test_preview"] for row in preview["steps"] if "test_preview" in row]
        for test in tests:
            if test["blocked_by"]:
                reject("test_resource_busy", "测试资源已被占用，请先查询原测试。", runs=test["blocked_by"])
        guard_handoff(self.manager, {"devices": record["binding_generations"], "bindings": record["bindings"]})
        meta["artifacts"] = {}
        for step in inputs:
            root = Path(record["bindings"][workspace(step)])
            meta["artifacts"][step["id"]] = await asyncio.to_thread(_artifact, root, step["source"])
        meta["review_token"] = digest([meta, preview["review_token"]])
        return record, meta, preview, attachments

    async def preflight(self, selection):
        record, meta, preview, _ = await self._plan(selection)
        endpoints = {resource for step in preview["steps"] if step["kind"] == "test"
                     for resource in step["test_preview"]["resources"] if resource.startswith("endpoint:")}
        return {"state": "ready", "workflow_id": record["id"], "revision": record["revision"],
                "test_endpoints": sorted(endpoints),
                **meta, "steps": preview["steps"], "next": "verify run" if meta["mode"] == "verify" else "deploy"}

    def lookup(self, request_id):
        self.flows.library._check_request_id(request_id)
        result = self.batches.get(request_id) or self.submission(request_id)
        if not result:
            raise RemoteError("verification_not_found", "未查到原验证回执，请核对请求编号。", {"request_id": request_id})
        return result

    def submission(self, request_id):
        row = self.runner.db.execute("""SELECT id,state,json_extract(context,'$.verification.intent')
          FROM workflow_runs WHERE request_id=? AND json_extract(context,'$.verification.intent') IS NOT NULL""",
                                     (request_id,)).fetchone()
        if not row:
            return None
        return {"id": row[0], "state": row[1], "request_id": request_id, "intent": row[2]}

    async def submit(self, selection, request_id, review_token=None):
        return await self.start(selection, request_id, review_token)

    async def start(self, selection, request_id, review_token, *, batch=None):
        intent = digest([_selection(selection), batch])
        self.flows.library._check_request_id(request_id)
        async with self.lock:
            if self.batches.get(request_id):
                reject("request_conflict", "该编号已用于批量验证。")
            existing = self.submission(request_id)
            if existing:
                if existing["intent"] != intent:
                    reject("request_conflict", "请求编号已用于其他验证。", run_id=existing["id"])
                return {**existing, "duplicate": True}
            record, meta, preview, attachments = await self._plan(selection)
            if review_token is not None and meta["review_token"] != review_token:
                reject("workflow_review_changed", "预检后的设备、方案、脚本或包有变化，请重新核对。")
            if "workflow" in selection and review_token is None:
                reject("workflow_review_required", "首次使用未绑定到项目的工作流，请先运行 verify preflight。")
            result = await self.runner.start(
                record["id"], record["definition"], record["bindings"], attachments, request_id,
                record["revision"], target_generations=record["binding_generations"],
                require_library_revision=True, review_token=preview["review_token"],
                verification={**meta, "intent": intent, "batch": batch})
        return {"id": result["id"], "request_id": request_id, "state": result["state"]}

    async def release(self, run_id, confirmed_request_id):
        """Manual disposition only clears the scheduling fence, never updates evidence."""
        async with self.runner.start_lock:
            run, context, _ = self.runner._record(run_id)
            meta = context.get("verification")
            if not meta or run["state"] != "unknown" or confirmed_request_id != run["request_id"]:
                reject("verification_release_denied", "仅可在人工确认原任务已停止后解除待核实的占用。")
            from .session_identity import request_actor
            meta["released"] = True
            meta["released_by"] = request_actor()
            with self.runner.db:
                self.runner.db.execute("UPDATE workflow_runs SET context=? WHERE id=?", (json.dumps(context), run_id))
            return {"id": run_id, "state": "unknown", "reservation_released": True}

    def recipe(self, run_id):
        result = report(self.manager, run_id)
        if (result["state"] != "succeeded" or result["test_verdict"] != "pass"
                or result["tests_skipped"] or any(s.get("version_matched") is False for s in result["timeline"])):
            reject("verification_unproven", "只能从证据完整、测试通过的运行提取验证方案。")
        run, context, _ = self.runner._record(run_id)
        definition = context["definition"]
        validate_chain(definition, "verify")
        from .board_project import portable
        portable(definition, run["bindings"])
        return {"definition": definition, "scripts": run["script_sha256"], "sha256": digest(definition)}

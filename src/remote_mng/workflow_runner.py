"""Durable, shared execution of a reviewed workflow revision and its local bindings."""

from __future__ import annotations

import asyncio
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil
import time
import uuid
import weakref

from .errors import RemoteError, definite_rejection
from .session_identity import caller_scope, request_actor, session_source
from .workflow_definition import validate_definition
from .workflow_diagnostics import observe_pending_receipts, step_diagnostic
from .workflow_execution import StepExecutor, directory_identity, invalid, project_path
from .workflow_files import local_environment_path
from .workflow_package import bound_workspace, read_project_script, script_workspace


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)


def _missing():
    return RemoteError("workflow_run_not_found", "未找到这次工作流运行。")


def _retryable_index(run, definition):
    """A completed prefix, one confirmed failure and an undispatched suffix."""
    if run["state"] != "failed" or run.get("stop_requested") or len(run["steps"]) != len(definition["steps"]):
        return None
    failed = None
    for index, (step, spec) in enumerate(zip(run["steps"], definition["steps"], strict=True)):
        needs = [run["steps"][index-1]["id"]] if index else []
        if step["id"] != spec["id"] or spec["when"] != "success" or spec["needs"] != needs:
            return None
        if failed is None and step["state"] == "succeeded":
            continue
        if failed is None and step["state"] == "failed" and step.get("resource", {}).get("request_id"):
            proof = step.get("evidence", {})
            if (spec.get("produces") or spec.get("artifact")) and (
                    proof.get("command_completed") or proof.get("reason") == "artifact_not_created_or_updated"):
                return None
            failed = index
        elif failed is None or step["state"] != "skipped" or step.get("resource") or step.get("reason") != "condition_unmet":
            return None
        # Finishing the first attempt released its input lease.
        if spec.get("session_from") and any(s["id"] == spec["session_from"] for s in run["steps"][:failed]):
            return None
    return failed


def _stage_scripts(directory, definition, bindings, attachments):
    scripts = {}
    for filename in definition["requires"]:
        source = attachments.get(filename)
        if source is None:
            role = script_workspace(definition, filename, bindings=bindings)
            source = read_project_script(bindings[role], filename)
        data = source.encode("utf-8")
        destination = project_path(directory / "scripts", filename)
        destination.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        destination.write_bytes(data)
        destination.chmod(0o700)
        scripts[filename] = hashlib.sha256(data).hexdigest()
    return scripts


def _has_snapshot(step):
    evidence = step.get("evidence", {})
    return evidence.get("artifact") or evidence.get("produced_file")


def _has_file_choice(step):
    return bool(step.get("selected_file") or step.get("conflict_resolution", {}).get("decision") == "overwrite")


class WorkflowRunner:
    def __init__(self, manager):
        self.manager = manager
        self.db = manager.store.db
        self.root = manager.config.home / "workflow-runs"
        self.active = {}
        self.drivers = {}
        self.children = {}
        self.workspace_locks = weakref.WeakValueDictionary()
        self.start_lock = asyncio.Lock()
        self.closing = False
        self.db.execute("""CREATE TABLE IF NOT EXISTS workflow_runs(
            id TEXT PRIMARY KEY, workflow_id TEXT NOT NULL, request_id TEXT NOT NULL, revision INTEGER NOT NULL,
            name TEXT NOT NULL, state TEXT NOT NULL, intent TEXT NOT NULL, created_at REAL NOT NULL,
            updated_at REAL NOT NULL, record TEXT NOT NULL, context TEXT NOT NULL,
            UNIQUE(workflow_id,request_id))""")
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS workflow_runs_recent ON workflow_runs(created_at DESC,id)"
        )
        self.db.execute(
            "CREATE INDEX IF NOT EXISTS workflow_runs_by_workflow ON workflow_runs(workflow_id,created_at DESC,id)"
        )
        self.db.execute("CREATE INDEX IF NOT EXISTS workflow_runs_by_state ON workflow_runs(state)")
        self.db.commit()
        # A driver that lost its process cannot safely infer the extent of a write.
        # A checkpoint waiting only for human approval has no outstanding dispatch.
        for (raw,) in self.db.execute("SELECT record FROM workflow_runs WHERE state='running'").fetchall():
            run = json.loads(raw)
            if (not run.get("stop_requested")
                    and any(s["state"] == "waiting" and (_has_file_choice(s) or s.get("conflict")) for s in run["steps"])
                    and all(s["state"] not in {"running", "unknown"} for s in run["steps"])):
                # A durable file checkpoint precedes dispatch of any approved write.
                run["state"] = "waiting"
                self._save(run)
            else:
                self._interrupt(run)

    def resume_file_selections(self):
        if self.closing or self.manager.maintenance:
            return
        rows = self.db.execute("""SELECT DISTINCT r.id FROM workflow_runs r, json_each(r.record, '$.steps') s
            WHERE r.state='waiting' AND json_extract(s.value,'$.state')='waiting'
            AND (json_extract(s.value,'$.selected_file') IS NOT NULL
                 OR json_extract(s.value,'$.conflict_resolution.decision')='overwrite')""").fetchall()
        for (run_id,) in rows:
            self._executor(run_id)
            self._launch(run_id)

    def _interrupt(self, run):
        reason = "update_shutdown" if run.get("update_id") else "manager_interrupted"
        unknown = False
        for step in run["steps"]:
            if step["state"] == "running":
                step.update(state="unknown", reason=reason)
            if step["state"] == "unknown":
                unknown = True
            elif step["state"] in {"queued", "waiting"}:
                step.update(state="skipped", reason=reason)
        run.update(state="unknown" if unknown else "stopped", reason=reason)
        self._save(run)

    def _save(self, run):
        run["updated_at"] = time.time()
        with self.db:
            self.db.execute(
                "UPDATE workflow_runs SET state=?,updated_at=?,record=? WHERE id=?",
                (run["state"], run["updated_at"], _json(run), run["id"]),
            )

    def _record(self, run_id):
        row = self.db.execute(
            """SELECT r.record,r.context,l.revision
               FROM workflow_runs r LEFT JOIN workflow_library l ON l.id=r.workflow_id WHERE r.id=?""", (run_id,)
        ).fetchone()
        if not row:
            raise _missing()
        return json.loads(row[0]), json.loads(row[1]), row[2]

    def get(self, run_id):
        run, context, current = self._record(run_id)
        definition = context["definition"]
        index = _retryable_index(run, definition)
        if index is not None and run["revision"] == current and self._has_retry_inputs(run):
            try:
                self._check_retry_bindings(context)
            except RemoteError as error:
                run["retry_blocked_reason"] = error.message
            else:
                step = run["steps"][index]
                run["retryable_step"] = {"id": step["id"], "label": step["label"],
                                         "request_id": step["resource"]["request_id"]}
        skipped = []
        for number, (step, spec) in enumerate(zip(run["steps"], definition["steps"], strict=True), 1):
            if step["state"] in {"failed", "unknown"} and "diagnostic" not in step:
                step["diagnostic"] = self._diagnose(run, step, spec, number)
            elif step["state"] == "skipped":
                skipped.append({"id": step["id"], "label": step["label"], "step_number": number})
            if step["state"] == "unknown":
                observe_pending_receipts(self.manager, step["diagnostic"], step.get("resource") or {})
        return {**run, "definition": definition, "current_revision": current,
                "revision_changed": current is not None and current != run["revision"], "skipped_steps": skipped}

    def _diagnose(self, run, step, spec, number):
        from .redact import Redactor, target_secrets
        diagnostic = step_diagnostic(run, step, spec, number, self.manager.store)
        # Command text and bindings can contain known credentials as well as logs.
        secrets = []
        for key in run.get("target_bindings", {}):
            try:
                target = self.manager.config.target(run["bindings"][key])
            except RemoteError:
                continue
            secrets.extend(target_secrets(target))
        redactor = Redactor(secrets)
        for field in ("location", "cwd", "source_location", "source_path", "destination_path", "reason", "command", "excerpt"):
            if field in diagnostic:
                diagnostic[field] = redactor.clean(diagnostic[field])
        return diagnostic

    def _has_retry_inputs(self, run):
        # Older versions removed terminal run snapshots. A run with no frozen
        # files can still be continued; never silently rebuild an old artifact.
        directory = self.root / run["id"]
        return (all((directory / "scripts" / name).is_file() for name in run.get("script_sha256", {}))
                and all((directory / "artifacts" / ("step-" + step["id"])).is_file()
                        for step in run["steps"] if _has_snapshot(step)))

    def _check_retry_bindings(self, context):
        for role, device in context["devices"].items():
            self.manager.target_check_binding(context["bindings"][role], device["target_generation"],
                                             device["target_config_fingerprint"])
        for role, identity in context["workspaces"].items():
            if directory_identity(context["bindings"][role]) != identity:
                raise invalid("原项目目录已被替换，请核对原运行的绑定。")

    def request_get(self, workflow_id, request_id):
        row = self.db.execute(
            "SELECT id FROM workflow_runs WHERE workflow_id=? AND request_id=?", (workflow_id, request_id)
        ).fetchone()
        if not row:
            raise _missing()
        return self.get(row[0])

    def list(self, workflow_id=None, limit=100, offset=0):
        if type(limit) is not int or type(offset) is not int or not (1 <= limit <= 200 and offset >= 0):
            raise RemoteError("invalid_params", "请选择有效的分页范围。")
        where = "" if workflow_id is None else " WHERE workflow_id=?"
        args = () if workflow_id is None else (workflow_id,)
        fields = ("id", "workflow_id", "request_id", "revision", "name", "state", "created_at", "updated_at")
        total = self.db.execute("SELECT count(*) FROM workflow_runs" + where, args).fetchone()[0]
        # Only the selected page is expanded. Full command output and raw histories
        # stay in the run record until callers open the individual run.
        query = ("SELECT " + ",".join(fields) + """, (
                SELECT json_object('state',json_extract(s.value,'$.state'),'label',json_extract(s.value,'$.label'),
                    'step_number',CAST(s.key AS INTEGER)+1,'location',json_extract(s.value,'$.diagnostic.location'),
                    'reason',COALESCE(json_extract(s.value,'$.diagnostic.reason'),json_extract(s.value,'$.error.message')))
                FROM json_each(r.record,'$.steps') s WHERE json_extract(s.value,'$.state') IN ('failed','unknown')
                ORDER BY CASE json_extract(s.value,'$.state') WHEN 'unknown' THEN 0 ELSE 1 END,CAST(s.key AS INTEGER)
                LIMIT 1),
                CASE WHEN r.state IN ('running','waiting') AND NOT coalesce(json_extract(r.record,'$.stop_requested'),0)
                THEN (SELECT json_object('step_id',json_extract(s.value,'$.id'),'step_number',CAST(s.key AS INTEGER)+1,
                      'label',json_extract(s.value,'$.label'),'destination_location',json_extract(s.value,'$.conflict.destination_location'),
                      'destination_path',json_extract(s.value,'$.conflict.destination_path'))
                      FROM json_each(r.record,'$.steps') s WHERE json_extract(s.value,'$.state')='waiting'
                      AND json_type(s.value,'$.conflict')='object' AND json_type(s.value,'$.conflict_resolution') IS NULL
                      ORDER BY CAST(s.key AS INTEGER) LIMIT 1) END
                FROM workflow_runs r""" + where + " ORDER BY created_at DESC,id LIMIT ? OFFSET ?")
        rows = self.db.execute(query,
            (*args, limit, offset),
        )
        items = []
        for row in rows:
            item = dict(zip(fields, row[:-2], strict=True))
            if row[-1]:
                item["conflict"] = json.loads(row[-1])
            if row[-2]:
                issue = json.loads(row[-2])
                if issue["location"] is None or issue["reason"] is None:
                    # Pre-diagnostic receipts have only the archived environment and evidence.
                    run, context, _ = self._record(item["id"])
                    number = issue["step_number"]
                    diagnostic = self._diagnose(run, run["steps"][number - 1], context["definition"]["steps"][number - 1], number)
                    issue.update(location=diagnostic["location"], reason=diagnostic["reason"])
                item["issue"] = issue
            items.append(item)
        return {
            "runs": items,
            "total": total,
            "limit": limit,
            "offset": offset,
        }

    def overview_summary(self):
        """Read the active or latest run without opening its output or contacting a device."""
        select = "SELECT id,name,state,updated_at FROM workflow_runs"
        row = self.db.execute(select + """
            WHERE state IN ('running','waiting') ORDER BY updated_at DESC,id LIMIT 1
        """).fetchone()
        if row is None:
            row = self.db.execute(select + " ORDER BY created_at DESC,id LIMIT 1").fetchone()
        if row is None:
            return None
        run_id, name, state, updated_at = row
        targets = [target for (target,) in self.db.execute("""
            SELECT DISTINCT b.value FROM workflow_runs r, json_each(r.record,'$.bindings') b
            JOIN json_each(r.context,'$.devices') d ON d.key=b.key
            WHERE r.id=? ORDER BY b.value
        """, (run_id,))]
        steps = [
            {"number": number, "label": label, "state": step_state}
            for number, label, step_state in self.db.execute("""
                SELECT CAST(s.key AS INTEGER)+1,json_extract(s.value,'$.label'),json_extract(s.value,'$.state')
                FROM workflow_runs r, json_each(r.record,'$.steps') s WHERE r.id=?
                ORDER BY CAST(s.key AS INTEGER)
            """, (run_id,))
        ]
        shown = 3
        present = {"running", "waiting", "failed", "unknown"}
        if state in {"running", "waiting"}:
            present.add("queued")
        current = next((index for index, step in enumerate(steps) if step["state"] in present), len(steps) - 1)
        start = max(0, min(current - 1, len(steps) - shown))
        return {
            "id": run_id, "name": name, "state": state, "updated_at": updated_at,
            "targets": targets,
            "step_count": len(steps), "succeeded_steps": sum(step["state"] == "succeeded" for step in steps),
            "steps": steps[start:start + shown],
        }

    def update_blockers(self):
        ids = [
            row[0]
            for row in self.db.execute("SELECT id FROM workflow_runs WHERE state IN ('running','waiting')")
        ]
        return [{"code": "active_workflows", "count": len(ids), "ids": ids}] if ids else []

    def prepare_update_shutdown(self, update_id):
        self.closing = True
        result = []
        records = self.db.execute("SELECT id FROM workflow_runs WHERE state IN ('running','waiting')").fetchall()
        for (run_id,) in records:
            executor = self._executor(run_id)
            run = executor.run
            run.update(stop_requested=True, update_id=update_id)
            for step in run["steps"]:
                if step["state"] in {"queued", "waiting"}:
                    step.update(state="skipped", reason="update_shutdown")
            if run["state"] == "waiting":
                run.update(state="stopped", reason="update_shutdown")
            self._save(run)
            result.append({"id": run["id"], "state": run["state"]})
        return result

    def target_blockers(self, name, generation):
        rows = self.db.execute(
            """
            SELECT DISTINCT r.id,r.state FROM workflow_runs r, json_each(r.context,'$.devices') d
            WHERE r.state IN ('running','waiting')
              AND json_extract(d.value,'$.target_generation')=?
              AND EXISTS (SELECT 1 FROM json_each(r.context,'$.bindings') b
                          WHERE b.key=d.key AND b.value=?)
        """,
            (generation, name),
        )
        return [
            {
                "kind": "workflow",
                "id": id,
                "state": state,
                "target": name,
                "view": "operations",
                "message": "工作流仍在运行或等待确认，请先查看该次运行。",
            }
            for id, state in rows
        ]

    def _context(self, definition, bindings, generations):
        roles = definition["roles"]
        if set(bindings) != {r["key"] for r in roles} or not all(
            isinstance(v, str) and v for v in bindings.values()
        ):
            raise RemoteError("workflow_binding_required", "请先绑定本机设备和项目目录。")
        context = {"definition": definition, "bindings": dict(bindings), "devices": {}, "workspaces": {}}
        for role in roles:
            key = role["key"]
            value = bindings[key]
            if role["kind"] == "workspace":
                root = bound_workspace(role, value)
                context["bindings"][key] = str(root)
                context["workspaces"][key] = directory_identity(root)
            else:
                identity = self.manager.target_check_binding(value)
                if generations is not None and generations.get(key) != identity["target_generation"]:
                    raise RemoteError("target_binding_changed", "此名称对应的设备已经变化，请重新绑定。")
                context["devices"][key] = identity
        for number, step in enumerate(definition["steps"], 1):
            if step["kind"] == "transfer" and "from_role" not in step and not all(
                step.get(k) for k in ("workspace", "source", "destination")
            ):
                raise invalid("请在传输步骤设置本地项目、来源文件和远端目标。")
            if step["kind"] == "session" and "{{" in step["action"]:
                raise invalid("前台会话输入须为已核对的固定单行命令。")
            if definition["version"] == 2:
                try:
                    self._check_channels(step, context)
                except RemoteError as exc:
                    raise RemoteError(exc.code, exc.message, {
                        "step_id": step["id"], "step_number": number, "role": step["role"],
                        "field": "role", "business_input": "not_sent", **exc.details,
                    }) from exc
                locations = [(step["role"], field) for field in ("cwd", "produces", "destination_dir")]
                if "from_role" in step:
                    locations.append((step["from_role"], "source"))
                for role, field in locations:
                    value = step.get(field)
                    if role in context["workspaces"] and value and "{{" not in value:
                        # Validate the path on its own host before any earlier command can run.
                        # The file itself may only come into existence during this workflow.
                        path = value.replace("*", "x").replace("?", "x") if field == "produces" else value
                        try:
                            resolved = local_environment_path(Path(context["bindings"][role]), path)
                            # Only independent starting steps can require a path to exist already.
                            # A preceding command may generate a file or extract a working directory.
                            if not step["needs"]:
                                if field in {"cwd", "destination_dir"} and not resolved.is_dir():
                                    raise invalid(f"{'工作目录' if field == 'cwd' else '接收目录'}不存在或不是目录：{resolved}")
                                if field == "source" and not resolved.is_file():
                                    raise invalid(f"找不到指定的源文件：{resolved}")
                        except RemoteError as exc:
                            raise RemoteError(exc.code, f"第 {number} 步「{step['label']}」{exc.message}", {
                                **exc.details, "business_input": "not_sent", "step_id": step["id"],
                                "step_number": number, "field": field, "role": role, "path": value,
                            }) from exc
        return context

    def _check_channels(self, step, context):
        """Fail before dispatch when a route or permission is missing from the saved configuration."""
        role = step["role"]
        devices, bindings = context["devices"], context["bindings"]
        action = {"remote": "exec", "job": "job", "session": "session"}.get(step["kind"])
        if action and role in devices:
            self.manager.config.target(bindings[role], action)
        file_roles = set()
        if step["kind"] == "transfer":
            file_roles.update((role, step.get("from_role")))
        if "produces" in step:
            file_roles.add(role)
        for key in file_roles.intersection(devices):
            endpoint = self.manager.file_endpoint(bindings[key])
            if not endpoint["available"]:
                raise RemoteError("workflow_file_channel_unavailable",
                                  f"「{step['label']}」需要设备 {bindings[key]} 的 SSH 文件通道。",
                                  {"step_id": step["id"], "role": key, "reason": endpoint["reason"],
                                   "field": "from_role" if key == step.get("from_role") else "role"})

    def preflight(self, record):
        definition = record["definition"]
        context = self._context(definition, record["bindings"], record["binding_generations"])
        bindings = context["bindings"]
        steps = []
        for spec in definition["steps"]:
            row = {key: spec[key] for key in ("id", "kind", "label", "role", "action", "script", "command_mode",
                                               "cwd", "produces", "artifact", "source", "destination",
                                               "destination_dir") if key in spec}
            row["location"] = bindings.get(spec["role"])
            if spec["kind"] == "transfer":
                row["source_location"] = bindings.get(spec.get("from_role") or spec.get("workspace"))
                row["overwrite"] = spec.get("overwrite", False)
            steps.append(row)
        return {"id": record["id"], "revision": record["revision"], "steps": steps}

    async def start(
        self, workflow_id, definition, bindings, attachments, request_id, revision, target_generations=None
    ):
        if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 160:
            raise RemoteError("invalid_request_id", "请在启动前提供稳定的请求编号。")
        definition = deepcopy(validate_definition(definition))
        bindings = dict(bindings)
        attachment_hashes = {
            p: hashlib.sha256(text.encode("utf-8")).hexdigest() for p, text in attachments.items()
        }
        intent = hashlib.sha256(
            _json([definition, bindings, attachment_hashes, revision, target_generations]).encode()
        ).hexdigest()
        async with self.start_lock:
            row = self.db.execute(
                "SELECT intent,record FROM workflow_runs WHERE workflow_id=? AND request_id=?",
                (workflow_id, request_id),
            ).fetchone()
            if row:
                if row[0] != intent:
                    raise RemoteError("request_conflict", "这个请求编号已用于其他工作流参数或版本。")
                return json.loads(row[1])
            context = self._context(definition, bindings, target_generations)
            run_id = uuid.uuid4().hex
            directory = self.root / run_id
            directory.mkdir(parents=True, mode=0o700)
            try:
                context["scripts"] = await asyncio.to_thread(
                    _stage_scripts, directory, definition, context["bindings"], attachments
                )
                if self.closing or self.manager.closing or self.manager.maintenance:
                    raise RemoteError("update_in_progress", "管理器正在退出或更新。")
                # The binding may have changed while scripts were being read.
                for role, identity in context["devices"].items():
                    self.manager.target_check_binding(
                        bindings[role], identity["target_generation"], identity["target_config_fingerprint"]
                    )
                now = time.time()
                steps = [
                    {"id": s["id"], "label": s["label"], "kind": s["kind"], "state": "queued"}
                    for s in definition["steps"]
                ]
                run = {
                    "id": run_id,
                    "workflow_id": workflow_id,
                    "created_by": request_actor(),
                    "revision": revision,
                    "request_id": request_id,
                    "name": definition["name"],
                    "state": "running",
                    "created_at": now,
                    "updated_at": now,
                    "bindings": dict(bindings),
                    "target_bindings": context["devices"],
                    "script_sha256": context["scripts"],
                    "steps": steps,
                }
                with self.db:
                    self.db.execute(
                        "INSERT INTO workflow_runs VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            run_id,
                            workflow_id,
                            request_id,
                            revision,
                            run["name"],
                            "running",
                            intent,
                            now,
                            now,
                            _json(run),
                            _json(context),
                        ),
                    )
            except BaseException:
                shutil.rmtree(directory, ignore_errors=True)
                raise
            self._attach(run, context)
            self._launch(run_id)
            return deepcopy(run)

    def _attach(self, run, context):
        executor = StepExecutor(
            self.manager, run, context, self.root / run["id"], lambda: self._save(run), self.workspace_locks
        )
        self.active[run["id"]] = executor
        self.children[run["id"]] = {}
        return executor

    def _executor(self, run_id):
        if run_id in self.active:
            current = self.active[run_id]
            return current if current.run["state"] in {"waiting", "running"} else None
        run, context, _ = self._record(run_id)
        if run["state"] not in ("waiting", "running"):
            return None
        return self._attach(run, context)

    def _launch(self, run_id):
        task = self.drivers.get(run_id)
        if not task or task.done():
            run = self.active[run_id].run if run_id in self.active else self.get(run_id)
            with caller_scope(run.get("continued_by") or run.get("created_by") or session_source()):
                self.drivers[run_id] = self.manager.launch(self._drive(run_id))

    async def retry(self, run_id, step_id, expected_request_id):
        async with self.start_lock:
            run = self.get(run_id)
            step = next((s for s in run["steps"] if s["id"] == step_id), {})
            if any(prior["resource"]["request_id"] == expected_request_id for prior in step.get("attempts", [])):
                return run
            if run["revision_changed"]:
                raise RemoteError("workflow_conflict", "工作流或绑定已修改，请核对新版本和原运行。")
            retryable = run.pop("retryable_step", {})
            if retryable.get("id") != step_id or retryable.get("request_id") != expected_request_id:
                raise RemoteError("workflow_not_retryable", "此步骤无法按这次失败记录继续，请查看原运行。")
            driver = self.drivers.get(run_id)
            if driver:
                await asyncio.shield(driver)
            # Always use the original revision, device identities and staged files.
            # Check the current definition even if only its location bindings changed.
            if self.manager.workflows.library.get(run["workflow_id"])["revision"] != run["revision"]:
                raise RemoteError("workflow_conflict", "工作流或绑定已修改，请核对新版本和原运行。")
            if self.closing or self.manager.closing or self.manager.maintenance:
                raise RemoteError("update_in_progress", "管理器正在退出或更新。")
            run, context, _ = self._record(run_id)
            step = next(s for s in run["steps"] if s["id"] == step_id)
            self._check_retry_bindings(context)
            index = run["steps"].index(step)
            attempts = step.pop("attempts", [])
            attempts.append(dict(step))
            for pending in run["steps"][index:]:
                metadata = {key: pending[key] for key in ("id", "label", "kind")}
                pending.clear()
                pending.update(metadata, state="queued")
            step["attempts"] = attempts
            run.update(state="running", continued_by=request_actor())
            self._save(run)
            self._attach(run, context)
            self._launch(run_id)
            return deepcopy(run)

    async def approve(self, run_id, step_id):
        run = self.get(run_id)
        step = next((s for s in run["steps"] if s["id"] == step_id), None)
        if not step or step["kind"] != "confirm":
            raise RemoteError("invalid_workflow_approval", "请选择等待人工确认的步骤。")
        if step["state"] == "succeeded":
            return run
        if step["state"] != "waiting" or run.get("stop_requested"):
            raise RemoteError("workflow_not_waiting", "该步骤当前没有等待确认。")
        executor = self._executor(run_id)
        current = next(s for s in executor.run["steps"] if s["id"] == step_id)
        current.update(
            state="succeeded", output="已确认", finished_at=time.time(), evidence={"confirmed": True}
        )
        executor.run["state"] = "running"
        self._save(executor.run)
        self._launch(run_id)
        return deepcopy(executor.run)

    async def select_file(self, run_id, step_id, path, expected_request_id):
        if not isinstance(path, str) or not 1 <= len(path) <= 4096:
            raise invalid("请选择本次运行列出的文件。")
        run = self.get(run_id)
        step = next((s for s in run["steps"] if s["id"] == step_id), {})
        if step.get("resource", {}).get("request_id") != expected_request_id:
            raise RemoteError("workflow_selection_conflict", "步骤状态已变化，请刷新原运行后选择。")
        if "selected_file" in step:
            if step["selected_file"] == path:
                return run
            raise RemoteError("workflow_selection_conflict", "这次运行已选择其他文件，请查看原记录。")
        if (step.get("state") != "waiting" or path not in step.get("candidates", [])
                or run.get("stop_requested") or self.closing):
            raise RemoteError("workflow_not_waiting", "该步骤未等待所选文件，请查看原运行。")
        executor = self._executor(run_id)
        current = next(s for s in executor.run["steps"] if s["id"] == step_id)
        # Journal the choice before the driver may read the file or dispatch a dependent step.
        current.update(selected_file=path, selected_by=request_actor())
        current.pop("instruction", None)
        executor.run["state"] = "running"
        self._save(executor.run)
        self._launch(run_id)
        return deepcopy(executor.run)

    async def resolve_conflict(self, run_id, step_id, expected_request_id, conflict_id, decision):
        if decision not in ("keep", "overwrite"):
            raise RemoteError("invalid_params", "请选择仅本次覆盖或保留原文件并停止。")
        run = self.get(run_id)
        step = next((s for s in run["steps"] if s["id"] == step_id), {})
        if step.get("resource", {}).get("request_id") != expected_request_id:
            raise RemoteError("workflow_selection_conflict", "这次选择与原传输冲突不匹配，请刷新运行记录。")
        prior = next((entry["resolution"] for entry in step.get("previous_conflicts", [])
                      if entry["conflict"]["id"] == conflict_id), None)
        if step.get("conflict", {}).get("id") == conflict_id:
            prior = step.get("conflict_resolution")
        elif prior is None:
            raise RemoteError("workflow_selection_conflict", "接收文件状态已变化，请核对最新的同名文件。")
        if prior:
            if prior["decision"] == decision:
                return run
            raise RemoteError("workflow_selection_conflict", "这次冲突已作出其他选择，请查看原记录。")
        if self.closing or self.manager.maintenance or step.get("state") != "waiting" or run.get("stop_requested"):
            raise RemoteError("workflow_not_waiting", "该步骤当前未等待覆盖选择。")
        executor = self._executor(run_id)
        if decision == "overwrite":
            if run["revision_changed"] or executor.blocked_reason():
                raise RemoteError("workflow_conflict", "工作流已变更或存在待核实操作，请核对原运行。")
            self._check_retry_bindings(executor.context)
        current = next(s for s in executor.run["steps"] if s["id"] == step_id)
        current["conflict_resolution"] = {"decision": decision, "conflict_id": conflict_id,
                                          "decided_by": request_actor(), "decided_at": time.time()}
        current.pop("instruction", None)
        if decision == "keep":
            executor.run["stop_requested"] = True
            for pending in executor.run["steps"]:
                if pending["state"] in ("queued", "waiting"):
                    reason = "file_conflict_kept" if pending is current else "stop_requested"
                    pending.update(state="skipped", reason=reason, finished_at=time.time())
        else:
            # Preserve the first upload receipt on the conflict. A guarded overwrite has
            # its own request ID, so a lost acknowledgement cannot resolve to the conflict.
            resource = current["resource"]
            for key in ("upload_request_id", "upload_operation_id", "operation_id"):
                resource.pop(key, None)
            resource.get("original_requests", {}).pop("upload", None)
        executor.run["state"] = "running"
        self._save(executor.run)
        self._launch(run_id)
        return deepcopy(executor.run)

    async def stop(self, run_id):
        executor = self._executor(run_id)
        if not executor:
            return self.get(run_id)
        executor.run["stop_requested"] = True
        for step in executor.run["steps"]:
            if step["state"] in ("queued", "waiting"):
                step.update(state="skipped", reason="stop_requested")
        self._save(executor.run)
        self._launch(run_id)
        return deepcopy(executor.run)

    async def _one(self, executor, spec, step):
        try:
            if step.get("conflict_resolution", {}).get("decision") == "overwrite":
                with caller_scope(step["conflict_resolution"]["decided_by"]):
                    result = await executor.files.overwrite(spec, step)
            elif "selected_file" in step:
                result = await executor.select_file(spec, step, step["selected_file"])
            else:
                result = await executor.execute(spec, step)
        except asyncio.CancelledError:
            step.update(state="unknown", reason="update_shutdown" if executor.run.get("update_id") else "manager_interrupted")
            raise
        except RemoteError as exc:
            error = executor.redact_error(spec, exc)
            for field in ("session_id", "operation_id", "job_id"):
                if error["details"].get(field) and exc.code != "request_conflict":
                    step["resource"][field] = error["details"][field]
            rejected = definite_rejection(error) or exc.code in {"test_managed_target", "test_resource_busy"}
            state = "failed" if rejected else "unknown"
            result = {"state": state, "error": error}
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            result = {
                "state": "failed",
                "error": {"code": "workflow_file_unavailable", "message": "请检查绑定目录、文件和读写权限。"},
            }
        except Exception:
            result = {
                "state": "unknown",
                "error": {"code": "workflow_result_unknown", "message": "无法确认步骤结果，请查阅原资源。"},
            }
        step.update(result)
        if step["state"] in {"failed", "unknown"}:
            number = executor.run["steps"].index(step) + 1
            step["diagnostic"] = self._diagnose(executor.run, step, spec, number)
        if step["state"] != "waiting":
            step["finished_at"] = time.time()
        self._save(executor.run)

    def _schedule(self, executor, specs, children):
        run = executor.run
        if self.closing:
            return False
        states = {s["id"]: s["state"] for s in run["steps"]}
        blocked = executor.blocked_reason()
        changed = False
        for step in run["steps"]:
            if step["state"] not in {"queued", "waiting"}:
                continue
            spec = specs[step["id"]]
            if blocked:
                step.update(state="skipped", reason=blocked)
            elif step["state"] == "waiting":
                if not _has_file_choice(step) or len(children) >= 4:
                    continue
                step["state"] = "running"
                run["state"] = "running"
                self._save(run)
                children[step["id"]] = asyncio.create_task(self._one(executor, spec, step))
            else:
                parents = [states[id] for id in spec["needs"]]
                if not all(s in {"succeeded", "failed", "skipped"} for s in parents):
                    continue
                allowed = spec["when"] == "settled" or (
                    any(s == "failed" for s in parents)
                    if spec["when"] == "failure"
                    else all(s == "succeeded" for s in parents)
                )
                if not allowed:
                    step.update(state="skipped", reason="condition_unmet")
                elif spec["kind"] == "confirm":
                    try:
                        instruction = executor._text(spec.get("action", ""))
                        step.update(state="waiting", instruction=instruction)
                    except RemoteError as exc:
                        step.update(state="failed", error=exc.as_dict())
                elif len(children) < 4:
                    intent = run["id"] + "/" + step["id"]
                    if step.get("attempts"):
                        intent += "/" + step["attempts"][-1]["resource"]["request_id"]
                    req = hashlib.sha256(intent.encode()).hexdigest()[:32]
                    step.update(state="running", started_at=time.time(), resource={"request_id": req})
                    # Before the coroutine executes any external operation, durably record its intent.
                    self._save(run)
                    children[step["id"]] = asyncio.create_task(self._one(executor, spec, step))
                else:
                    continue
            states[step["id"]] = step["state"]
            changed = True
        return changed

    async def _drive(self, run_id):
        executor = self.active[run_id]
        run = executor.run
        children = self.children[run_id]
        specs = {s["id"]: s for s in executor.context["definition"]["steps"]}
        try:
            while True:
                changed = self._schedule(executor, specs, children)
                if changed:
                    self._save(run)
                if children:
                    done, _ = await asyncio.wait(
                        tuple(children.values()), return_when=asyncio.FIRST_COMPLETED
                    )
                    for task in done:
                        task.result()
                    for id in [id for id, t in children.items() if t in done]:
                        del children[id]
                    continue
                states = {s["id"]: s["state"] for s in run["steps"]}
                if "queued" in states.values() and changed:
                    continue
                if "waiting" in states.values():
                    run["state"] = "waiting"
                elif "unknown" in states.values():
                    run["state"] = "unknown"
                elif run.get("stop_requested"):
                    run["state"] = "stopped"
                elif "failed" in states.values():
                    parents = {id for spec in specs.values() for id in spec["needs"]}
                    run["state"] = (
                        "partial"
                        if any(states[id] == "succeeded" for id in states.keys() - parents)
                        else "failed"
                    )
                else:
                    run["state"] = "succeeded"
                break
        except asyncio.CancelledError:
            raise
        except Exception:
            self._interrupt(run)
        finally:
            if children:
                for child in children.values():
                    child.cancel()
                await asyncio.gather(*children.values(), return_exceptions=True)
                children.clear()
            if run["state"] == "running":
                self._interrupt(run)
            if run["state"] != "waiting":
                await executor.release_sessions()
            self._save(run)
            if run["state"] != "waiting":
                self.active.pop(run_id, None)
                self.children.pop(run_id, None)
                if run["state"] != "unknown":
                    retryable = _retryable_index(run, executor.context["definition"]) is not None
                    frozen = run.get("script_sha256") or any(_has_snapshot(s) for s in run["steps"])
                    # Upload staging belongs to the finished attempt. Only script
                    # and artifact snapshots are used to continue a failed run.
                    discard = executor.directory / "uploads" if retryable and frozen else executor.directory
                    await asyncio.to_thread(shutil.rmtree, discard, True)
            self.drivers.pop(run_id, None)

    async def close(self):
        self.closing = True
        tasks = list(self.drivers.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for executor in list(self.active.values()):
            await executor.release_sessions()
        self.active.clear()

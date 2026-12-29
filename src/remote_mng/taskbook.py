"""A durable, single-user journal connecting agent actions with their evidence.

The journal records intent before dispatch. It never retries an uncertain write,
and task completion describes recorded steps, not inferred business correctness.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
import uuid
from functools import cache

from .errors import RemoteError, business_input_not_sent, definite_rejection
from .redact import Redactor, target_secrets
from .session_identity import REQUEST_SOURCE, request_actor


ALLOWED_METHODS = frozenset({
    "exec.start", "transfer.start", "job.start", "job.install", "job.status",
    "session.open", "session.step", "session.leave", "session.close", "target.check", "target.inspect",
    "session.shell.enable", "session.exec", "session.shared.run", "session.interrupt", "job.health",
})
_TARGET_METHODS = {method for method in ALLOWED_METHODS if not method.startswith("session.")}
_TARGET_METHODS.update({"session.open", "session.shared.run"})
_TERMINAL = {"succeeded", "failed", "cancelled"}
_SECRET_KEY = re.compile(r"(?:token|password|passphrase|secret|authorization|api[_-]?key|private[_-]?key)", re.I)
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")


def _retryable_helper_rejection(error):
    code = error.get("code")
    return (code in {"helper_not_installed", "helper_upgrade_required"}
            or code in {"helper_home_unavailable", "helper_shell_required"} and business_input_not_sent(error))


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _identifier(value, name):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise RemoteError("invalid_task_id", f"{name} must be 1..128 ASCII letters, digits, '.', '_', ':' or '-'")
    return value


_TASK_STATES = """WITH states AS (
            SELECT t.rowid seq,t.data,count(s.id) step_count,CASE
                WHEN max(json_extract(s.data,'$.state')='failed') THEN 'failed'
                WHEN max(json_extract(s.data,'$.state') IN ('unknown','needs_attention')) THEN 'needs_attention'
                WHEN max(json_extract(s.data,'$.state') IN ('running','dispatching','cancel_requested','pending'))
                    OR NOT json_extract(t.data,'$.sealed') THEN 'running'
                WHEN count(s.id)=0 THEN 'needs_attention'
                WHEN max(json_extract(s.data,'$.state')='cancelled') THEN 'cancelled'
                ELSE 'succeeded' END state
            FROM taskbook_tasks t LEFT JOIN taskbook_steps s ON t.id=s.task_id GROUP BY t.rowid
)"""


class TaskBook:
    def __init__(self, manager, *, on_sealed=None):
        self.manager = manager
        self.on_sealed = on_sealed
        self.db = manager.store.db
        self.db.execute("CREATE TABLE IF NOT EXISTS taskbook_tasks (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
        self.db.execute("""CREATE TABLE IF NOT EXISTS taskbook_steps (
            task_id TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(task_id,id))""")
        self.db.commit()
        # A daemon restart is not evidence that the remote action failed.
        self.db.execute("""CREATE INDEX IF NOT EXISTS taskbook_recovery_state
            ON taskbook_steps(json_extract(data,'$.state'),json_extract(data,'$.method'))""")
        rows = self.db.execute("""SELECT task_id,data FROM taskbook_steps WHERE json_extract(data,'$.state')='dispatching'
            OR (json_extract(data,'$.state')='unknown' AND json_extract(data,'$.method')='job.start'
                AND COALESCE(json_extract(data,'$.last_confirmed_state'),'')=''
                AND COALESCE(json_extract(data,'$.result'),'') IN ('','{}','[]',0)
                AND json_extract(data,'$.error.details.operation_id') IS NOT NULL)""").fetchall()
        for task_id, raw in rows:
            task = self._task(task_id)
            step = json.loads(raw)
            if step["state"] == "dispatching":
                step.update(state="unknown", error={"code": "observation_interrupted",
                            "message": "Local dispatch was interrupted; inspect the resource before new work"})
                self._save_step(task["id"], step)
            elif (step["state"] == "unknown" and step.get("method") == "job.start"
                  and not step.get("last_confirmed_state") and not step.get("result")):
                # An older task may hold a preflight rejection as unknown.
                # Accept only its own original submission error, not a later
                # job.status error (which can also say its input was not sent).
                error = step.get("error", {})
                resource = step.get("resource", {})
                operation_id = error.get("details", {}).get("operation_id")
                if operation_id and operation_id == resource.get("operation_id") and business_input_not_sent(error):
                    try:
                        ref = self.manager.store.get(operation_id)
                    except RemoteError:
                        continue
                    if (ref.get("kind") == "job_reference" and ref.get("state") in {"failed", "unknown"}
                            and ref.get("error", {}).get("code") == error.get("code") and ref.get("target") == task["target"]
                            and ref.get("job_id") == resource.get("job_id") and not ref.get("result")
                            and business_input_not_sent(ref.get("error", {}))):
                        step.update(state="failed", _definite_failure=True)
                        self._save_step(task["id"], step)

    def _tasks(self, limit=-1):
        return [json.loads(row[0]) for row in self.db.execute(
            "SELECT data FROM taskbook_tasks ORDER BY rowid DESC LIMIT ?", (limit,))]

    def _task(self, id):
        row = self.db.execute("SELECT data FROM taskbook_tasks WHERE id=?", (id,)).fetchone()
        if row is None:
            raise RemoteError("task_not_found", "Unknown task", {"task_id": id})
        return json.loads(row[0])

    def _require_target(self, task):
        lifecycle = getattr(self.manager, "lifecycle", None)
        if lifecycle is None:
            return
        generation = task.get("target_generation")
        if not generation and not self._steps(task["id"]):
            task["target_generation"] = lifecycle.current(task["target"])
            self._save_task(task)
            return
        lifecycle.require(task["target"], generation)

    def _steps(self, id):
        return [json.loads(row[0]) for row in self.db.execute(
            "SELECT data FROM taskbook_steps WHERE task_id=? ORDER BY rowid", (id,))]

    def _save_task(self, task):
        self.db.execute("INSERT OR REPLACE INTO taskbook_tasks VALUES (?,?)", (task["id"], _json(task)))
        self.db.commit()

    def _save_step(self, task_id, step):
        step["updated_at"] = time.time()
        self.db.execute("""INSERT INTO taskbook_steps VALUES (?,?,?)
            ON CONFLICT(task_id,id) DO UPDATE SET data=excluded.data""", (task_id, step["id"], _json(step)))
        task = self._task(task_id)
        task["updated_at"] = step["updated_at"]
        self._save_task(task)

    def _redactor(self, target, params=None):
        secrets = []
        try:
            secrets.extend(target_secrets(self.manager.config.target(target)))
        except (AttributeError, RemoteError):
            pass

        def collect(value, sensitive=False):
            if isinstance(value, dict):
                for key, item in value.items():
                    collect(item, sensitive or bool(_SECRET_KEY.search(key)) or key == "env")
            elif isinstance(value, (list, tuple)):
                for item in value:
                    collect(item, sensitive)
            elif sensitive and isinstance(value, str):
                secrets.append(value)

        collect(params or {})
        session = getattr(self.manager, "sessions", {}).get((params or {}).get("id"))
        if session and getattr(session, "redactor", None):
            secrets.extend(session.redactor.secrets)
        if (params or {}).get("sensitive"):
            secrets.extend(str(params[key]) for key in ("data", "command", "input") if params.get(key))
        return Redactor(secrets)

    def _safe(self, value, redactor, key="", depth=0):
        # Tokens and encoded output never enter the persistent journal or web views.
        if depth > 12:
            return "[TRUNCATED]"
        if _SECRET_KEY.search(key) or key == "data_base64":
            return "[REDACTED]"
        if isinstance(value, dict):
            if key == "env":
                return {redactor.clean(str(name)): "[REDACTED]" for name in value}
            return {redactor.clean(str(name)): self._safe(item, redactor, str(name), depth + 1)
                    for name, item in value.items() if not _SECRET_KEY.search(str(name)) and name != "data_base64"}
        if isinstance(value, (list, tuple)):
            return [self._safe(item, redactor, depth=depth + 1) for item in value[:200]]
        if isinstance(value, str):
            text = redactor.clean(value)
            return text if len(text) <= 16384 else text[:16384] + "[TRUNCATED]"
        return value

    def create(self, id, title, target, artifact=None, plan=None):
        _identifier(id, "Task id")
        if not isinstance(title, str) or not title.strip() or len(title) > 512:
            raise RemoteError("invalid_task", "A task title of 1..512 characters is required")
        if not isinstance(target, str) or not target or len(target) > 256:
            raise RemoteError("invalid_task", "A target alias is required")
        if artifact is not None and not isinstance(artifact, (str, dict)):
            raise RemoteError("invalid_task", "Artifact must be a path or metadata object")
        if plan is not None:
            if not isinstance(plan, list) or len(plan) > 200:
                raise RemoteError("invalid_task", "A proposed plan must be a list of at most 200 steps")
            for step in plan:
                if (not isinstance(step, dict) or set(step) - {"label", "method", "params"}
                        or step.get("method") not in ALLOWED_METHODS
                        or not isinstance(step.get("params", {}), dict)
                        or ("label" in step and (not isinstance(step["label"], str) or len(step["label"]) > 512))):
                    raise RemoteError("invalid_task", "Plan steps need a supported method, parameter object and optional label")
        try:
            intent = [title, target, artifact] + ([plan] if plan is not None else [])
            fingerprint = hashlib.sha256(_json(intent).encode()).hexdigest()
        except (TypeError, ValueError) as exc:
            raise RemoteError("invalid_task", "Task metadata must be JSON serializable") from exc
        old = self.db.execute("SELECT data FROM taskbook_tasks WHERE id=?", (id,)).fetchone()
        if old:
            if json.loads(old[0])["_fingerprint"] != fingerprint:
                raise RemoteError("task_conflict", "Task id is already bound to different metadata", {"task_id": id})
            return self._view(id)
        safe = self._safe({"title": title, "artifact": artifact, "plan": plan},
                          self._redactor(target, {"artifact": artifact, "plan": plan}))
        metadata = {"source": REQUEST_SOURCE.get(), "created_by": request_actor()}
        lifecycle = getattr(self.manager, "lifecycle", None)
        if lifecycle:
            try:
                metadata["target_generation"] = lifecycle.current(target)
            except RemoteError as exc:
                if exc.code != "target_not_found":
                    raise
        if plan is not None:
            metadata["plan"] = safe["plan"]
        try:
            metadata["config_revision"] = self.manager.config.snapshot(target)["revision"]
        except (AttributeError, RemoteError):
            pass
        now = time.time()
        self._save_task({"id": id, "title": safe["title"], "target": target, "artifact": safe["artifact"],
                         "created_at": now, "updated_at": now, "sealed": False, "cancel_requested": False,
                         "_fingerprint": fingerprint, **metadata})
        return self._view(id)

    def list(self, limit=100):
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise RemoteError("invalid_limit", "Task list limit must be 1..1000")
        return self._views(self._tasks(limit))

    def summaries(self, limit, *, redactor=None):
        return self._views(self._tasks(limit), summary=True, redactor=redactor)

    def summary_redactor(self, configs):
        return cache(lambda target: Redactor(target_secrets(configs.get(target, {}))))

    def dashboard_groups(self, offset=0, *, redactor=None, include_pending=False):
        """Global counts and bounded actionable rows from the same local step journal."""
        redact = redactor or cache(self._redactor)
        self._observe_pending(redact)
        rows = self.db.execute(_TASK_STATES + """, groups AS (
            SELECT *,CASE WHEN state='running' THEN 'active' ELSE 'attention' END category
            FROM states WHERE state IN ('running','failed','needs_attention')
            UNION ALL SELECT *,'pending' FROM states WHERE ? AND state='needs_attention'
        ), ranked AS (
            SELECT *,row_number() OVER (PARTITION BY category ORDER BY seq DESC) rn,
                count(*) OVER (PARTITION BY category) total FROM groups
        ) SELECT data,state,total,step_count,category FROM ranked WHERE rn>? AND rn<=? ORDER BY seq DESC""",
                               (include_pending, offset, offset + 100))
        result = {"active": [], "attention": [], "active_count": 0, "attention_count": 0}
        if include_pending:
            result.update(pending=[], pending_count=0)
        for raw, state, count, steps, group in rows:
            result[group + "_count"] = count
            result[group].append(self._summary_row(raw, state, steps, redact))
        return result

    def dashboard_pending(self, *, redactor):
        """Read only the task rows needed by the workspace attention list."""
        self._observe_pending(redactor)
        rows = self.db.execute(_TASK_STATES + """
            SELECT data,state,step_count,count(*) OVER () total FROM states
            WHERE state='needs_attention' ORDER BY seq DESC LIMIT 100""")
        pending = []
        total = 0
        for raw, state, steps, total in rows:
            pending.append(self._summary_row(raw, state, steps, redactor))
        return pending, total

    def page(self, query="", state="all", offset=0, limit=50):
        """Search the local journal before selecting a page, without polling devices."""
        groups = {"all": ("running", "needs_attention", "failed", "cancelled", "succeeded"),
                  "active": ("running",), "attention": ("needs_attention", "failed"),
                  "completed": ("succeeded", "cancelled", "failed")}
        if (not isinstance(query, str) or len(query) > 512 or not isinstance(state, str) or state not in groups
                or type(offset) is not int or not 0 <= offset < 2**53 or type(limit) is not int or not 1 <= limit <= 200):
            raise RemoteError("invalid_params", "Expected a task search, state group, nonnegative offset and limit 1..200")
        redact = cache(self._redactor)
        self._observe_pending(redact)
        states = groups[state]
        slots = ",".join("?" for _ in states)
        # A left join retains the total when a refresh leaves this page empty.
        sql = _TASK_STATES + f""", matches AS (
            SELECT * FROM states WHERE state IN ({slots}) AND (
                instr(lower(json_extract(data,'$.title')),lower(?)) OR
                instr(lower(json_extract(data,'$.id')),lower(?)) OR
                instr(lower(json_extract(data,'$.target')),lower(?))))
            SELECT p.data,p.state,p.step_count,t.total FROM (SELECT count(*) total FROM matches) t
            LEFT JOIN (SELECT * FROM matches ORDER BY seq DESC LIMIT ? OFFSET ?) p ON 1
            ORDER BY p.seq DESC"""
        term = query.strip()
        rows = self.db.execute(sql, (*states, term, term, term, limit, offset))
        items = []
        for raw, status, steps, total in rows:
            if raw is not None:
                items.append(self._summary_row(raw, status, steps, redact))
        return {"items": items, "total": total, "offset": offset, "limit": limit,
                "next_offset": offset + limit if offset + limit < total else None}

    def _summary_row(self, raw, state, steps, redact):
        task = json.loads(raw)
        view = {key: task[key] for key in ("id", "title", "target", "updated_at", "created_at") if key in task}
        return self._safe({**view, "state": state, "step_count": steps}, redact(task["target"]))

    def _observe_pending(self, redact):
        pending = [json.loads(data) for data, in self.db.execute("""SELECT t.data FROM taskbook_tasks t
            WHERE t.id IN (SELECT s.task_id FROM taskbook_steps s
                WHERE json_extract(s.data,'$.state') IN ('running','pending','unknown','cancel_requested','needs_attention')
                  AND json_extract(s.data,'$.resource.kind') IN ('operation','session','job'))""")]
        if pending:
            self._observe_tasks(pending, redact)

    def _observe_local(self, task_id):
        self._observe_tasks([self._task(task_id)], cache(self._redactor))

    def _observe_tasks(self, tasks, redactor):
        """Refresh only the local evidence referenced by this ordered page of tasks."""
        steps = {task["id"]: [] for task in tasks}
        generations = {task["id"]: task.get("target_generation") for task in tasks}
        linked_steps = {task["id"]: [] for task in tasks}
        operation_ids, job_keys = set(), set()
        for task_id, data in self.db.execute("""SELECT task_id,data FROM taskbook_steps
                WHERE task_id IN (SELECT value FROM json_each(?)) ORDER BY rowid""", (_json(list(steps)),)):
            step = json.loads(data)
            steps[task_id].append(step)
            if step.get("_definite_failure") or step["state"] == "dispatching":
                continue
            resource = step.get("resource") or {}
            if resource.get("kind") == "job":
                key = (generations[task_id], resource.get("target"), resource.get("job_id"))
                job_keys.add(key)
            elif resource.get("kind") in {"operation", "session"}:
                key = resource.get("id" if resource["kind"] == "operation" else "operation_id")
                if not key:
                    continue
                operation_ids.add(key)
            else:
                continue
            linked_steps[task_id].append((key, step))

        records = {}
        if operation_ids:
            records = {id: json.loads(data) for id, data in self.db.execute(
                "SELECT id,data FROM records WHERE id IN (SELECT value FROM json_each(?))",
                (_json(list(operation_ids)),))}
        for (data,) in self.db.execute("""
                SELECT r.data FROM json_each(?) AS requested CROSS JOIN records AS r
                WHERE r.kind='job_reference'
                  AND json_extract(r.data,'$.target_generation') IS json_extract(requested.value,'$[0]')
                  AND json_extract(r.data,'$.target') = json_extract(requested.value,'$[1]')
                  AND json_extract(r.data,'$.job_id') = json_extract(requested.value,'$[2]')
                ORDER BY r.rowid DESC""", (_json(list(job_keys)),)):
            record = json.loads(data)
            if definite_rejection(record.get("error", {})):
                continue
            key = (record.get("target_generation"), record["target"], record["job_id"])
            observed = record.get("observed_at", record.get("updated_at", 0))
            previous = records.get(key)
            if previous is None or observed > previous.get("observed_at", previous.get("updated_at", 0)):
                records[key] = record

        changed_steps, changed_tasks = {}, []
        for task in tasks:
            changed = []
            for key, step in linked_steps[task["id"]]:
                record = records.get(key)
                if record and self._apply_observation(step, record, redactor):
                    step["updated_at"] = time.time()
                    changed.append(step)
            if changed:
                task["updated_at"] = changed[-1]["updated_at"]
                changed_tasks.append(task)
                changed_steps[task["id"]] = changed
        if changed_steps:
            # Persist the same evidence that detail views and retries use, in one transaction.
            with self.db:
                self.db.execute("""INSERT INTO taskbook_steps SELECT t.key,json_extract(s.value,'$.id'),s.value
                    FROM json_each(?) t, json_each(t.value) s WHERE 1
                    ON CONFLICT(task_id,id) DO UPDATE SET data=excluded.data""", (_json(changed_steps),))
                self.db.execute("""INSERT INTO taskbook_tasks SELECT json_extract(value,'$.id'),value
                    FROM json_each(?) WHERE 1 ON CONFLICT(id) DO UPDATE SET data=excluded.data""", (_json(changed_tasks),))
        return steps

    def _apply_observation(self, step, record, target_redactor):
        resource = step["resource"]
        target = resource["target"]
        if resource["kind"] == "job":
            observed_at = record.get("observed_at", record.get("updated_at", 0))
            if observed_at <= (step.get("observed_at") or 0):
                return False
            state = record.get("state", "unknown")
            if step.get("last_confirmed_state") in _TERMINAL and state in {"running", "pending"}:
                return False
            result = {**record.get("result", {}), "state": state, "target": target, "job_id": record["job_id"]}
            resource["operation_id"] = record["id"]
        else:
            if step.get("_operation_updated_at") == record.get("updated_at") and step["state"] == self._result_state(step["method"], record):
                return False
            observed_at = record.get("updated_at", time.time())
            result = record
        redactor = target_redactor(target)
        step.update(state=self._result_state(step["method"], result), result=self._safe(result, redactor),
                    observed_at=observed_at, _operation_updated_at=record.get("updated_at"))
        if step["state"] != "unknown":
            step["last_confirmed_state"] = step["state"]
        if record.get("error"):
            step["error"] = self._safe(record["error"], redactor)
        else:
            step.pop("error", None)
        return True

    def _view(self, id, **page):
        return self._views([self._task(id)], **page)[0]

    def _views(self, tasks, summary=False, *, redactor=None, **page):
        target_redactor = redactor or cache(self._redactor)
        steps = self._observe_tasks(tasks, target_redactor)
        return [self._task_view(task, steps[task["id"]], target_redactor(task["target"]), summary, **page) for task in tasks]

    def _task_view(self, task, steps, redactor, summary, *, offset=0, limit=200, step_id=None):
        states = {step["state"] for step in steps}
        if "failed" in states:
            state = "failed"
        elif states & {"unknown", "needs_attention"}:
            state = "needs_attention"
        elif states & {"running", "dispatching", "cancel_requested", "pending"}:
            state = "running"
        elif not task["sealed"]:
            state = "running"
        elif not steps:
            state = "needs_attention"
        elif "cancelled" in states:
            state = "cancelled"
        else:
            state = "succeeded"
        task.update(state=state, outcome="steps_completed" if state == "succeeded" else state,
                    business_verification="not_inferred")
        if summary:
            fields = ("id", "title", "target", "artifact", "created_at", "updated_at", "state", "sealed",
                      "outcome", "business_verification")
            return {**self._safe({key: task[key] for key in fields if key in task}, redactor),
                    "step_count": len(steps)}
        public = self._safe({key: value for key, value in task.items() if not key.startswith("_")}, redactor)
        decisive = next((step["id"] for step in steps if step["state"] == "failed"), None)
        if decisive is None:
            decisive = next((step["id"] for step in steps if step["state"] in {"unknown", "needs_attention"}), None)
        if step_id is not None:
            offset = next((i for i, step in enumerate(steps) if step["id"] == step_id), None)
            if offset is None:
                raise RemoteError("task_step_not_found", "Unknown step in this task", {"task_id": task["id"], "step_id": step_id})
        end = offset + limit
        public.update(step_count=len(steps), offset=offset, next_offset=end if end < len(steps) else None,
                      decisive_step_id=redactor.clean(decisive) if decisive else None,
                      steps=[self._safe({k: v for k, v in step.items() if not k.startswith("_")}, redactor)
                             for step in steps[offset:end]])
        return public

    async def get(self, id, refresh=False, offset=0, limit=200, step_id=None):
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 200:
            raise RemoteError("invalid_params", "Task step offset must be nonnegative and limit must be 1..200")
        if step_id is not None:
            _identifier(step_id, "Step id")
        task = self._task(id)
        if refresh:
            self._require_target(task)
            resources = {(step["resource"]["target"], step["resource"]["job_id"])
                         for step in self._steps(id) if step.get("resource", {}).get("kind") == "job"
                         and not step.get("_definite_failure")}
            for target, job_id in sorted(resources):
                try:
                    result = await self.manager.dispatch("job.status", {"target": target, "job_id": job_id})
                except Exception as exc:
                    self._observe_job(id, target, job_id, error=self._error(exc))
                else:
                    self._observe_job(id, target, job_id, result=result)
        return self._view(id, offset=offset, limit=limit, step_id=step_id)

    def _observe_job(self, task_id, target, job_id, result=None, error=None):
        redactor = self._redactor(target, result)
        for step in self._steps(task_id):
            if step.get("_definite_failure"):
                continue
            resource = step.get("resource", {})
            if resource.get("kind") != "job" or resource.get("target") != target or resource.get("job_id") != job_id:
                continue
            step["observed_at"] = time.time()
            if error:
                step.update(state="unknown", error=self._safe(error, redactor))
            else:
                step.update(state=self._result_state(step["method"], result), result=self._safe(result, redactor))
                step.pop("error", None)
                if step["state"] != "unknown":
                    step["last_confirmed_state"] = step["state"]
            self._save_step(task_id, step)

    def seal(self, id):
        task = self._task(id)
        if task["sealed"]:
            return self._view(id)
        task.update(sealed=True, updated_at=time.time())
        self._save_task(task)
        result = self._view(id)
        if self.on_sealed:
            self.on_sealed(id, result["state"])
        return result

    @staticmethod
    def _result_state(method, result):
        if not isinstance(result, dict):
            return "unknown"
        state = result.get("state")
        if method == "session.shell.enable":
            return "observed" if result.get("shell", {}).get("state") == "ready" else "needs_attention"
        if method == "session.interrupt":
            return "observed" if result.get("outcome") == "interrupt_sent" else "unknown"
        if method == "session.step" and state == "succeeded":
            return "observed" if result.get("observation", {}).get("matched") else "unknown"
        if state in _TERMINAL | {"unknown", "running", "pending", "cancel_requested", "needs_attention"}:
            return state
        if method in {"job.start", "job.status", "job.cancel"}:
            return "running" if result.get("cancel_requested") else "unknown"
        observation = result.get("observation") or result.get("profile_observation")
        if isinstance(observation, dict):
            return "observed" if observation.get("matched") is True else "needs_attention"
        if "matched" in result:
            return "observed" if result["matched"] else "needs_attention"
        if method == "session.step":
            return "observed" if state in {"observed", "completed"} else "unknown"
        if method == "session.leave":
            if result.get("outcome") == "already_left" and result.get("written") is False:
                return "observed"  # Core has already confirmed the configured outer prompt.
            return "unknown"  # Input sent alone proves no resulting state.
        if "exit_code" in result:
            return "unknown" if result["exit_code"] is None else "succeeded" if result["exit_code"] == 0 else "failed"
        if result.get("connected") is False or result.get("ready") is False or result.get("ok") is False:
            return "needs_attention"
        return "succeeded"

    @staticmethod
    def _error(exc):
        return exc.as_dict() if isinstance(exc, RemoteError) else {
            "code": "dispatch_error", "message": "Dispatch or observation was interrupted; inspect the recorded resource"}

    def _resource(self, method, params, result=None):
        result = result if isinstance(result, dict) else {}
        target = params.get("target")
        if method in {"job.start", "job.status", "job.cancel"}:
            job_id = result.get("job_id") or params.get("job_id")
            return {"kind": "job", "id": job_id, "job_id": job_id, "target": target,
                    **({"operation_id": result["operation_id"]} if result.get("operation_id") else {})}
        if method.startswith("session."):
            id = result.get("session_id") or params.get("id") or result.get("id")
            resource = {"kind": "session", "id": id, "target": target} if id else None
            if resource and method == "session.exec":
                resource["operation_id"] = result.get("id") or self.manager.shell_commands.record_id(id, params.get("request_id"))
            if resource and method == "session.shared.run" and result.get("kind") == "session_exec":
                resource["operation_id"] = result["id"]
            if resource and method == "session.step":
                if result.get("kind") == "session_step" and result.get("id"):
                    resource["operation_id"] = result["id"]
                elif params.get("request_id") and hasattr(self.manager, "step_record_id"):
                    resource["operation_id"] = self.manager.step_record_id(id, params["request_id"])
            return resource
        if method in {"exec.start", "transfer.start"}:
            operation_id = result.get("id") or result.get("operation_id")
            if operation_id:
                return {"kind": "operation", "id": operation_id, "target": target}
        return None

    async def invoke(self, task_id, method, params, request_id, label=None):
        if method not in ALLOWED_METHODS:
            raise RemoteError("task_method_denied", "This method cannot be submitted as a task step", {"method": method})
        return await self._invoke(task_id, method, params, request_id, label)

    async def _invoke(self, task_id, method, params, request_id, label=None):
        task = self._task(task_id)
        self._require_target(task)
        _identifier(request_id, "Step request id")
        if not isinstance(params, dict):
            raise RemoteError("invalid_params", "Step parameters must be an object")
        if label is not None and (not isinstance(label, str) or len(label) > 512):
            raise RemoteError("invalid_params", "Step label must be at most 512 characters")
        params = dict(params)
        if params.get("target", task["target"]) != task["target"]:
            raise RemoteError("task_target_mismatch", "The step target must match its task target")
        if method in _TARGET_METHODS or method == "job.cancel":
            params.setdefault("target", task["target"])
        elif method.startswith("session."):
            record = self.manager.store.get(params.get("id"))
            if record.get("kind") != "session" or record.get("target") != task["target"]:
                raise RemoteError("task_target_mismatch", "The session must belong to this task target")
        try:
            # Authorization can rotate after a session claim without changing intent.
            excluded = {"control_token"}
            if method in {"session.step", "session.exec", "session.shared.run"}:
                excluded.add("timeout")
            if method == "session.shared.run":
                excluded.add("confirm_posix")
            fingerprint = hashlib.sha256(_json([method, {key: value for key, value in params.items()
                                                        if key not in excluded}]).encode()).hexdigest()
        except (TypeError, ValueError) as exc:
            raise RemoteError("invalid_params", "Step parameters must be JSON serializable") from exc
        old = next((step for step in self._steps(task_id) if step["id"] == request_id), None)
        retry_previous = None
        if old:
            if old["_fingerprint"] != fingerprint:
                raise RemoteError("task_step_conflict", "Step id already belongs to different input; it was not dispatched again")
            self._observe_local(task_id)
            old = next(step for step in self._steps(task_id) if step["id"] == request_id)
            if (method == "job.start" and old["state"] == "failed" and old.get("_definite_failure")
                    and _retryable_helper_rejection(old.get("error", {}))):
                # Retry a known Helper prerequisite rejection only on an explicit
                # invocation of the same step, with its original job ID.
                retry_previous = old
            else:
                if method in {"session.step", "session.exec", "session.shared.run"} and old["state"] == "unknown":
                    old = await self._reobserve_session(task_id, old, params)
                response = {"task_id": task_id, "step_id": request_id, "duplicate": True,
                            "state": old["state"], "result": old.get("result"), "resource": old.get("resource"),
                            "attempt_count": old.get("attempt_count", 1),
                            "advice": "Read task and resource state; uncertain actions were not sent again"}
                if old.get("error"):
                    response["error"] = old["error"]
                if old.get("_had_control_token"):
                    response["control_required"] = True
                    response["advice"] = "Use session.claim with this session id if control is needed; no token is stored"
                return response
        if task["sealed"] or task["cancel_requested"]:
            if method not in {"job.status", "job.cancel", "target.check", "target.inspect"}:
                raise RemoteError("task_sealed", "This task is no longer accepting actions; create a new task for new work")
        if method == "job.start" and not params.get("job_id"):
            params["job_id"] = (retry_previous["resource"]["job_id"] if retry_previous else uuid.uuid4().hex)
        redactor = self._redactor(task["target"], params)
        now = time.time()
        step = {"id": request_id, "label": redactor.clean(label or method), "method": method,
                "source": REQUEST_SOURCE.get(), "created_by": request_actor(),
                "state": "dispatching", "created_at": retry_previous["created_at"] if retry_previous else now,
                "attempt_count": retry_previous.get("attempt_count", 1) + 1 if retry_previous else 1,
                "observed_at": None,
                "parameters": self._safe(params, redactor), "_fingerprint": fingerprint}
        if retry_previous:
            last_rejection = retry_previous.get("last_rejection") or {
                "error": retry_previous["error"], "observed_at": retry_previous.get("observed_at"),
                "attempt": retry_previous.get("attempt_count", 1),
            }
            step.update(last_rejection=last_rejection, retry_reason=retry_previous["error"]["code"])
        resource = self._resource(method, {**params, "target": task["target"]})
        if resource:
            step["resource"] = resource
        self._save_step(task_id, step)
        try:
            result = await self.manager.dispatch(method, params)
        except BaseException as exc:
            error = self._error(exc)
            code = error["code"]
            definite = definite_rejection(error)
            step.update(state="failed" if definite else "unknown", error=self._safe(error, redactor),
                        observed_at=time.time(), _definite_failure=definite)
            retryable = method == "job.start" and definite and _retryable_helper_rejection(error)
            if retryable:
                step["last_rejection"] = {"error": self._safe(error, redactor),
                                          "observed_at": step["observed_at"], "attempt": step["attempt_count"]}
            details = error.get("details", {})
            resource = self._resource(method, {**params, "target": task["target"]}, details)
            if resource:
                step["resource"] = resource
            self._save_step(task_id, step)
            if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt, SystemExit)):
                raise
            raise RemoteError(code, redactor.clean(error["message"]),
                              {**self._safe(details, redactor), "task_id": task_id, "step_id": request_id,
                               "state": step["state"], "resource": step.get("resource"), "attempt_count": step["attempt_count"],
                               "advice": "Correct the Helper prerequisite, then invoke this same task step with unchanged parameters; no job was started"
                                         if retryable else
                                         "Inspect this task and resource; do not resubmit uncertain work"}) from exc
        redactor.secrets.update(self._redactor(task["target"], result if isinstance(result, dict) else {}).secrets)
        step.update(state=self._result_state(method, result), result=self._safe(result, redactor),
                    observed_at=time.time(), _had_control_token=isinstance(result, dict) and "control_token" in result)
        if step["state"] not in {"unknown", "needs_attention"}:
            step["last_confirmed_state"] = step["state"]
        if method.startswith("session."):
            step["evidence_kind"] = "terminal_observation" if step["state"] == "observed" else "session_lifecycle"
        resource = self._resource(method, {**params, "target": task["target"]}, result)
        if resource:
            step["resource"] = resource
        self._save_step(task_id, step)
        return {"task_id": task_id, "step_id": request_id, "duplicate": False, "state": step["state"], "result": result,
                "attempt_count": step["attempt_count"],
                **({"retry_reason": step["retry_reason"], "last_rejection": step["last_rejection"]} if retry_previous else {})}

    async def _reobserve_session(self, task_id, step, params):
        """Continue the core's existing observation, never create a second send intent."""
        resource = step.get("resource", {})
        operation_id = resource.get("operation_id")
        if not operation_id:
            return step
        try:
            record = self.manager.store.get(operation_id)
        except RemoteError:
            return step
        kind = "session_step" if step["method"] == "session.step" else "session_exec"
        id = params.get("id")
        if step["method"] == "session.shared.run":
            try:
                receipt = self.manager.shared_terminal.get(params["target"], params["request_id"])
            except RemoteError:
                return step
            if receipt["id"] != operation_id:
                return step
            id = receipt["session_id"]
        if (record.get("kind") != kind or record.get("session_id") != id
                or record.get("request_id") != params.get("request_id")):
            return step
        redactor = self._redactor(resource["target"], params)
        try:
            result = await self.manager.dispatch(step["method"], params)
        except Exception as exc:
            step.update(error=self._safe(self._error(exc), redactor), observed_at=time.time())
        else:
            step.update(state=self._result_state(step["method"], result), result=self._safe(result, redactor),
                        observed_at=time.time())
            step.pop("error", None)
            if step["state"] not in {"unknown", "needs_attention"}:
                step["last_confirmed_state"] = step["state"]
        self._save_step(task_id, step)
        return step

    async def cleanup(self, id, apply=False, expected_plan=None):
        """Only clean outputs of jobs this task started on its original device."""
        if not isinstance(apply, bool) or (apply and not expected_plan):
            raise RemoteError("invalid_cleanup", "Applying cleanup requires the unchanged preview plan")
        task = self._task(id)
        self._require_target(task)
        target = task["target"]
        ids = set()
        for step in self._steps(id):
            # A dispatch intent already contains the proposed job ID. Only
            # a receipt confirms ownership; observing a job never grants it.
            resource = step.get("resource", {})
            if (step.get("method") == "job.start" and not step.get("error") and not step.get("_definite_failure")
                    and resource.get("kind") == "job" and resource.get("target") == target and resource.get("job_id")
                    and (step.get("result") or {}).get("job_id") == resource["job_id"]):
                ids.add(resource["job_id"])
        if not ids:
            raise RemoteError("cleanup_unavailable", "This task has no accepted managed jobs to clean")
        return await self.manager.dispatch("job.cleanup", {
            "target": target, "job_ids": sorted(ids), "apply": apply, "expected_plan": expected_plan})

    async def cancel(self, id):
        task = self._task(id)
        self._require_target(task)
        resources = {(step["resource"]["target"], step["resource"]["job_id"])
                     for step in self._steps(id) if step["method"] == "job.start"
                     and step.get("resource", {}).get("kind") == "job"
                     and step["state"] not in _TERMINAL and not step.get("_definite_failure")}
        task.update(cancel_requested=True, sealed=True, updated_at=time.time(),
                    cancellation_scope="managed_durable_jobs_only", cancellation_job_count=len(resources))
        self._save_task(task)
        for target, job_id in sorted(resources):
            request_id = "cancel:" + hashlib.sha256(f"{target}\0{job_id}".encode()).hexdigest()[:32]
            try:
                await self._invoke(id, "job.cancel", {"target": target, "job_id": job_id}, request_id,
                                   "Request cancellation of managed remote job")
            except RemoteError:
                pass  # The persisted cancellation step reports the uncertainty.
        return self._view(id)

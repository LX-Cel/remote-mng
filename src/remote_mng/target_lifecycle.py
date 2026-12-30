"""Private device generations and reviewed deletion of local connection profiles.

A friendly target name is reusable; historical remote resources are not.  Binding
checks happen before creating a transport, and deletion never removes remote data.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import copy
from functools import wraps
import hashlib
import json
import time
import uuid

from .config import atomic_json
from .device_names import DeviceNames
from .errors import RemoteError, definite_rejection
from .transports import _transfer_target


_IDENTITY = frozenset({"host", "port", "protocol", "username", "helper_dir", "ssh_config"})
_ACTIVE = {"running", "pending", "queued", "dispatching", "open", "unknown", "needs_attention", "cancel_requested"}


def _retained_resources():
    return [
        {"kind": "history", "reason": "evidence_and_deduplication",
         "message": "保留任务日志、测试证据、设备代际和请求编号，防止丢失结果或重复执行。"},
        {"kind": "configuration_backups", "reason": "rollback_and_shared_references",
         "message": "保留配置回退资料、已保存凭据和主机指纹；它们可能被备份或其他设备引用。"},
        {"kind": "remote_services", "reason": "remote_state_not_inferred",
         "message": "不停止远端业务服务或删除共享 helper。关闭连接不证明普通远端进程已退出。"},
    ]


def _connection_identity(value, include_transfer=True):
    if value is None:
        return None
    result = {field: value.get(field) for field in _IDENTITY}
    result["protocol"] = value.get("protocol", "ssh")
    result["port"] = value.get("port") or (22 if result["protocol"] == "ssh" else 23)
    result["helper_dir"] = value.get("helper_dir", "~/.local/share/remote-mng")
    if value.get("transport"):
        result["transport"] = value["transport"]
    if value.get("jump"):
        result["jump"] = _connection_identity(value["jump"], False)
    if include_transfer:
        try:
            effective_transfer = _transfer_target(value)
            effective_transfer.pop("transfer", None)
            result["transfer"] = _connection_identity(effective_transfer, False)
        except RemoteError:
            result["transfer"] = None
    if value.get("proxy"):
        result["proxy"] = {field: value["proxy"].get(field) for field in ("type", "host", "port")}
    # Login routing can select a different downstream device. Credential values
    # and references can be repaired without changing that route.
    def route_only(item):
        if isinstance(item, dict):
            return {field: route_only(child) for field, child in item.items() if field not in {"send_env", "send_ref"}}
        if isinstance(item, list):
            return [route_only(child) for child in item]
        return item
    for field in ("login_steps", "login_flow"):
        if value.get(field):
            result[field] = route_only(value[field])
    return result


def changed_channels(before, after):
    """Compare resolved destinations after validation, without comparing secrets or UI drafts."""
    def destination(channel, config):
        if channel == "file":
            try:
                config = _transfer_target(config)
            except RemoteError:
                return None
        identity = _connection_identity(config, include_transfer=False)
        identity.pop("helper_dir", None)
        return (identity, config.get("known_hosts"), (config.get("jump") or {}).get("known_hosts"),
                (config.get("proxy") or {}).get("username"))

    return [channel for channel in ("terminal", "file") if destination(channel, before) != destination(channel, after)]


def _identity(config):
    return hashlib.sha256(json.dumps(_connection_identity(config), sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def checked_binding(config, generation):
    fingerprint = hashlib.sha256(json.dumps(config, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return {"target_generation": generation, "target_config_fingerprint": fingerprint}


def track_remote(method, activity="read", argument="target"):
    """Keep awaited remote work visible to device removal, including direct calls."""
    def decorate(function):
        @wraps(function)
        async def tracked(self, *args, **kwargs):
            manager = getattr(self, "manager", self)
            target = args[0] if args else kwargs.get(argument)
            track = getattr(getattr(manager, "lifecycle", None), "activity", None)
            if track is None:  # Small service stubs do not own runtime resources.
                return await function(self, *args, **kwargs)
            with track(target, method, activity):
                return await function(self, *args, **kwargs)
        return tracked
    return decorate


class TargetLifecycle:
    def __init__(self, manager):
        self.manager = manager
        self.config = manager.config
        self.db = manager.store.db
        self.deleting = set()
        self._activities: dict[str, tuple[dict, asyncio.Task | None]] = {}
        self.acknowledged_unknown = set()
        self.failed = False
        self.db.execute("""CREATE TABLE IF NOT EXISTS target_generations (
            generation TEXT PRIMARY KEY, name TEXT NOT NULL, identity TEXT NOT NULL,
            present INTEGER NOT NULL, created_at REAL NOT NULL)""")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS file_positions (
                generation TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, directory TEXT NOT NULL);
            CREATE TRIGGER IF NOT EXISTS retire_file_position
                AFTER UPDATE OF present ON target_generations
                WHEN OLD.present=1 AND NEW.present=0
                BEGIN DELETE FROM file_positions WHERE generation=OLD.generation; END;
        """)
        targets = self.config.read().get("targets", {})
        # Startup reconciles a crash after config.json replacement but before
        # the registry commit. Existing resource bindings are never reassigned.
        for name, generation, identity in self.db.execute(
                "SELECT name,generation,identity FROM target_generations WHERE present=1").fetchall():
            if name not in targets or identity != _identity(targets[name]):
                self.db.execute("UPDATE target_generations SET present=0 WHERE generation=?", (generation,))
        for name, value in targets.items():
            self._register(name, value)
        self.db.commit()
        self._migrate_legacy()
        self.names = DeviceNames(self)
        manager.store.record_binding = self.bind_record
        self.config.mutation_guard = self.guard_mutation
        self.config.mutation_committed = self.committed
        self.config.document_transform = self.prepare_document
        self.config.before_target_remove = self.prepare_removal
        self.config.after_target_remove = self.complete_removal
        atomic_json(self.config.home / "device-lifecycle.json", {"format": 1, "min_version": "0.10.0"})

    def annotate_file_positions(self, targets):
        positions = {row[0]: row[1:] for row in self.db.execute(
            "SELECT generation,fingerprint,directory FROM file_positions")}
        for item in targets:
            position = positions.get(item.get("target_generation"))
            endpoint = item.get("file_endpoint")
            if (position and position[0] == item.get("target_config_fingerprint")
                    and endpoint and endpoint.get("available")):
                endpoint["last_directory"] = position[1]

    def last_directory(self, binding):
        row = self.db.execute("SELECT directory FROM file_positions WHERE generation=? AND fingerprint=?",
                              (binding["target_generation"], binding["target_config_fingerprint"])).fetchone()
        return row[0] if row else None

    def remember_directory(self, target, binding, directory):
        # Successful, explicitly requested listings only. A replacement or a
        # changed file account must never inherit the previous working directory.
        with self.config.lock, self.db:
            if self.manager.target_check_binding(target) != binding:
                return
            self.db.execute("INSERT OR REPLACE INTO file_positions VALUES (?,?,?)",
                            (binding["target_generation"], binding["target_config_fingerprint"], directory))

    @contextmanager
    def activity(self, target, method, activity="read"):
        generation = self.current(target)
        identifier = uuid.uuid4().hex
        operation = {"id": identifier, "target": target, "target_generation": generation,
                     "method": method, "activity": activity}
        self._activities[identifier] = (operation, asyncio.current_task())
        try:
            yield
        finally:
            self._activities.pop(identifier, None)

    def activity_tasks(self):
        """Snapshot tasks with in-flight remote calls, including calls outside RPC."""
        return {task for _, task in self._activities.values() if task is not None}

    def _row(self, name):
        return self.db.execute("SELECT generation,identity FROM target_generations WHERE name=? AND present=1",
                               (name,)).fetchone()

    def _register(self, name, value, *, fresh=False):
        identity = _identity(value)
        old = self._row(name)
        if old and old[1] == identity and not fresh:
            return old[0]
        self.db.execute("UPDATE target_generations SET present=0 WHERE name=?", (name,))
        generation = uuid.uuid4().hex
        self.db.execute("INSERT INTO target_generations VALUES (?,?,?,?,?)",
                        (generation, name, identity, 1, time.time()))
        return generation

    def _migrate_legacy(self):
        # Before this feature, identity edits/deletion were blocked by history.
        # Bind those existing records once, before allowing a name to be reused.
        name = "target_bindings_v1"
        if self.db.execute("SELECT 1 FROM state_migrations WHERE name=?", (name,)).fetchone():
            return
        with self.db:
            for table in ("records", "taskbook_tasks"):
                rows = self.db.execute(f"""SELECT id,data FROM {table} WHERE json_extract(data,'$.target') IS NOT NULL
                    AND COALESCE(json_extract(data,'$.target_generation'),'')=''""").fetchall()
                for id, raw in rows:
                    record = json.loads(raw)
                    row = self._row(record["target"])
                    record["target_generation"] = row[0] if row else "legacy-missing-" + uuid.uuid4().hex
                    self.db.execute(f"UPDATE {table} SET data=? WHERE id=?", (json.dumps(record, ensure_ascii=False), id))
            self.db.execute("INSERT INTO state_migrations VALUES (?)", (name,))

    def current(self, name, *, allow_deleting=False, reconcile=True):
        if self.failed:
            raise RemoteError("target_registry_unavailable", "设备身份记录需要恢复，请重启管理器后重试。")
        if name in self.deleting and not allow_deleting:
            raise RemoteError("target_deleting", "设备正在删除，请等待当前操作完成。", {"target": name})
        value = self.config.read().get("targets", {}).get(name)
        if value is None:
            raise RemoteError("target_not_found", "设备配置已删除；历史记录仍然保留。", {"target": name})
        row = self._row(name)
        if row is None or row[1] != _identity(value):
            if not reconcile:
                raise RemoteError("target_binding_changed", "Device configuration changed; refresh the target before connecting")
            # Covers an out-of-band config edit without rebinding old records.
            generation = self._register(name, value)
            self.db.commit()
            if row:
                self.names.update_label(row[0])
            return generation
        return row[0]

    def bindings_for(self, targets):
        """Caller holds the config lock and supplies one configuration snapshot."""
        return {name: checked_binding(targets[name], generation)
                for name, generation in self.generations_for(targets, reconcile=True).items()}

    def generations_for(self, targets, *, reconcile):
        """Match registered identities to a locked config snapshot; pure reads skip replacements."""
        if self.failed:
            return {}
        current = {name: (gen, identity) for name, gen, identity in self.db.execute(
            "SELECT name,generation,identity FROM target_generations WHERE present=1")}
        result = {}
        for name, cfg in targets.items():
            if name in self.deleting:
                continue
            row = current.get(name)
            if row and row[1] == _identity(cfg):
                gen = row[0]
            elif reconcile:
                with self.db:
                    gen = self._register(name, cfg)
                if row:
                    self.names.update_label(row[0])
            else:
                continue
            result[name] = gen
        return result

    def bind_record(self, record):
        if not record.get("target"):
            return record
        old = self.db.execute("SELECT data FROM records WHERE id=?", (record["id"],)).fetchone()
        if old:
            generation = json.loads(old[0]).get("target_generation")
            if generation:
                record["target_generation"] = generation
                return record
        if not record.get("target_generation"):
            row = self._row(record["target"])
            record["target_generation"] = row[0] if row else "unbound-" + uuid.uuid4().hex
        return record

    def require(self, name, generation):
        try:
            current = self.current(name)
        except RemoteError as exc:
            if exc.code != "target_not_found":
                raise
            current = None
        if not generation or current != generation:
            raise RemoteError("target_binding_changed", "原设备已删除或连接身份已更改。此历史记录不会发送到同名新设备。",
                              {"target": name, "reason": "historical_device_binding", "view": "tasks"})
        return current

    def require_job(self, name, job_id):
        generation = self.current(name)
        stale = self.db.execute("""SELECT 1 FROM records WHERE kind='job_reference'
            AND json_extract(data,'$.target')=? AND json_extract(data,'$.job_id')=?
            AND json_extract(data,'$.target_generation') IS NOT ? LIMIT 1""", (name, job_id, generation)).fetchone()
        if stale:
            raise RemoteError("target_binding_changed", "这个作业编号属于原设备，不会发送到同名新设备。",
                              {"target": name, "job_id": job_id, "reason": "historical_device_binding", "view": "tasks"})
        return generation

    def committed(self, name, before, after, *, title=None):
        replaced = before is not None and (after is None or _identity(before) != _identity(after))
        previous = self._row(name) if replaced else None
        new_label = None
        try:
            if after is None:
                self.db.execute("UPDATE target_generations SET present=0 WHERE name=?", (name,))
            elif before is None or replaced:
                # A managed edit keeps the human label. It never transfers a
                # generation, authorization, working directory or pending work.
                if previous:
                    title = self.names.labels().get(previous[0])
                generation = self._register(name, after, fresh=True)
                if title and title != name:
                    new_label = (generation, title)
                    self.db.execute("INSERT INTO device_names VALUES (?,?)", new_label)
                administration = getattr(getattr(self.manager, "console", None), "administration", None)
                if previous and administration is not None:
                    administration.device_packages.inherit_requirements(previous[0], generation)
                # Moving Helper storage separates job histories but retains the
                # same terminal and file endpoints. Keep their monitoring eligibility.
                if previous and {**before, "helper_dir": None} == {**after, "helper_dir": None}:
                    self.manager.monitoring.inherit_routes(previous[0], generation)
            elif not self._row(name):
                self._register(name, after)
            self.db.commit()
            if previous:
                self.names.update_label(previous[0])
            if new_label:
                self.names.update_label(*new_label)
        except Exception:
            # Never silently route historical work using an uncertain registry.
            self.failed = True
            raise
        if previous:
            # Synchronous remove/import/restore may commit without an async
            # review. Cancel only the retired generation's local observations.
            self.manager.monitoring.request_cancel(previous[0])

    def committed_document(self, before, after, *, titles=None):
        for name in set(before.get("targets", {})) | set(after.get("targets", {})):
            old, new = before.get("targets", {}).get(name), after.get("targets", {}).get(name)
            if old != new:
                self.committed(name, old, new, title=(titles or {}).get(name))

    @staticmethod
    def _prune_testing(document, names):
        result = copy.deepcopy(document)
        testing = result.get("testing")
        if not isinstance(testing, dict):
            return result
        for name in names:
            testing.get("devices", {}).pop(name, None)
        for name, definition in list(testing.get("definitions", {}).items()):
            allowed = [target for target in definition.get("allowed_targets", []) if target not in names]
            if allowed:
                definition["allowed_targets"] = allowed
            else:
                del testing["definitions"][name]
        return result

    def prepare_document(self, before, after):
        removed = set(before.get("targets", {})) - set(after.get("targets", {}))
        return self._prune_testing(after, removed) if removed else after

    def guard_testing_configuration(self, before, after):
        removed = set(before.get("targets", {})) - set(after.get("targets", {}))
        pruned = self._prune_testing(before, removed)
        if (removed and before.get("profiles") == after.get("profiles")
                and pruned.get("testing") == after.get("testing")):
            # Only dropping bindings for deleted targets. Their live resources
            # are checked individually by guard_mutation, including aliases.
            return
        self.manager.testing.guard_config_change(before, after)

    def describe(self, name):
        generation = self.current(name, allow_deleting=True)
        records = [r for r in self.manager.store.list()
                   if r.get("target") == name and r.get("target_generation") == generation]
        tasks = [task for task in self.manager.taskbook._tasks()
                 if task.get("target") == name and task.get("target_generation") == generation]
        operation_tasks, job_tasks = {}, {}
        for task in tasks:
            for step in self.manager.taskbook._steps(task["id"]):
                resource = step.get("resource") or {}
                if resource.get("kind") == "job" and resource.get("target") == name:
                    job_tasks[resource.get("job_id")] = task["id"]
                operation_id = resource.get("id") if resource.get("kind") == "operation" else resource.get("operation_id")
                if operation_id:
                    operation_tasks[operation_id] = task["id"]
        blockers, sessions, unknown = [], [], []
        counts = {"sessions": 0, "jobs": 0, "operations": 0, "tasks": 0, "tests": 0}
        def block(kind, identifier, state, message, view, **navigation):
            blockers.append({"kind": kind, "id": identifier, "state": state, "message": message,
                             "view": view, "target": name, **navigation})
        def uncertain(kind, identifier, state, view):
            unknown.append({"kind": kind, "id": identifier, "state": state, "view": view, "target": name,
                            "message": "此普通操作的远端结果尚不确定。删除仅移除本地设备配置，保留未知记录，不终止远端进程。"})
        for operation, _ in self._activities.values():
            if operation["target"] == name and operation["target_generation"] == generation:
                method = operation["method"]
                view = "files" if method.startswith("file.") else "sessions" if method.startswith("session.") else "tasks"
                block("remote_operation", operation["id"], "running",
                      f"设备操作 {method} 正在进行，请等待结束后重新检查。", view,
                      method=method, activity=operation["activity"])
        opening = getattr(self.manager, "opening_targets", {}).get(name, 0)
        if opening:
            block("opening_session", None, "connecting", f"有 {opening} 个终端正在连接，请稍后重试。", "sessions")
        testing = getattr(self.manager, "testing", None)
        if testing:
            try:
                conflicts = set(testing._conflicts(testing._resources(name)))
            except RemoteError:
                conflicts = set()
            counts["tests"], held_tests = testing.target_ownership(name, conflicts)
            for run_id, state in held_tests:
                block("test", run_id, state, "交互测试仍在排队、运行或等待核实，请先处理该测试。", "testing")
            for run_id in testing.target_runtime_blockers(name):
                if not any(item["id"] == run_id and item["kind"] == "test" for item in blockers):
                    block("test", run_id, "running", "测试正在完成本地收尾，请稍后重新检查。", "testing")
        blockers.extend(self.manager.workflows.target_blockers(name, generation))
        for record in records:
            kind, state = record.get("kind"), record.get("state")
            if kind == "session":
                session = self.manager.sessions.get(record["id"])
                if session:
                    if record.get("shell", {}).get("active_operation"):
                        block("session", record["id"], state, "终端仍有未结束的 Shell 命令，请先查看结果。", "sessions")
                    else:
                        sessions.append({"id": record["id"], "state": state, "controller": session.controller,
                                         "message": "关闭此终端连接；远端普通进程的后续状态无法保证。"})
                else:
                    counts["sessions"] += 1
                continue
            if kind not in {"job_reference", "exec", "transfer", "session_step", "session_exec", "console_file_request"}:
                continue
            rejected = definite_rejection(record.get("error") or {})
            if kind == "job_reference" and record.get("result"):
                # Older releases attached subsequent remote observations to rejected attempts.
                if rejected and state in {"succeeded", "failed"}:
                    state = record["result"].get("state", "unknown")
                rejected = False
            if kind == "job_reference" and state not in _ACTIVE and state not in {"succeeded", "failed"}:
                # Legacy helpers could have returned an unrecognized state.
                state = "unknown"
            if state in {"unknown", "needs_attention"} and kind != "job_reference" and not rejected:
                uncertain(kind, record["id"], state, "tasks")
                counts["operations"] += 1
            elif state in _ACTIVE and not rejected:
                navigation = {"operation_id": record["id"]}
                task_id = operation_tasks.get(record["id"])
                if kind == "job_reference":
                    navigation["job_id"] = record.get("job_id")
                    task_id = task_id or job_tasks.get(record.get("job_id"))
                if task_id:
                    navigation["task_id"] = task_id
                block(kind, record["id"], state, "任务仍在执行或结果尚未核实，请先查看该记录。", "tasks", **navigation)
            else:
                counts["jobs" if kind == "job_reference" else "operations"] += 1
        for task in tasks:
            self.manager.taskbook._observe_local(task["id"])
            steps = self.manager.taskbook._steps(task["id"])
            unresolved = [s for s in steps if s.get("state") in _ACTIVE and not s.get("_definite_failure")]
            active = [s for s in unresolved if s.get("state") not in {"unknown", "needs_attention"}
                      or s.get("resource", {}).get("kind") == "job" or s.get("method", "").startswith("job.")]
            if active:
                block("task", task["id"], "needs_attention", "任务包含运行中或结果未核实的步骤，请先处理。", "tasks")
            elif unresolved:
                uncertain("task", task["id"], "needs_attention", "tasks")
                counts["tasks"] += 1
            else:
                counts["tasks"] += 1
        document = self.config.read()
        effects = {"device_binding": name in document.get("testing", {}).get("devices", {}), "definitions": []}
        for test_name, definition in document.get("testing", {}).get("definitions", {}).items():
            if name in definition.get("allowed_targets", []):
                remaining = [x for x in definition["allowed_targets"] if x != name]
                effects["definitions"].append({"name": test_name, "action": "retain_other_targets" if remaining else "remove_definition",
                                                "remaining_targets": remaining})
        revision = self.config._revision(document)
        from .console_files import ensure_console_files
        file_preview = ensure_console_files(self.manager).preview_target(name, generation)
        blockers.extend(file_preview["blockers"])
        plan = {"name": name, "generation": generation, "revision": revision,
                "blockers": blockers, "sessions": sorted(s["id"] for s in sessions), "unknown": unknown,
                "testing_effects": effects, "file_cleanup_plan": file_preview["plan_id"]}
        plan_id = hashlib.sha256(json.dumps(plan, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        return {"name": name, "dry_run": True, "revision": revision, "plan_id": plan_id,
                "can_delete": not blockers, "blockers": blockers, "history_counts": counts,
                "closeable_sessions": sessions, "testing_effects": effects, "history_preserved": True,
                "remote_files_changed": False, "warnings": unknown, "unknown_records": unknown,
                "cleanup_preview": {"connections": sessions, "files": file_preview, "retained": _retained_resources()}}

    def guard_mutation(self, name, before, after):
        """Apply test and device ownership rules before editing configuration."""
        if before is None and after is not None and self.names.labels():
            self.names.check_title(name, name)
        testing = getattr(self.manager, "testing", None)
        if testing:
            testing.guard_mutation(name, before, after)
        self._guard_identity_change(name, before, after)

    def _guard_identity_change(self, name, before, after):
        if name in self.deleting:
            raise RemoteError("target_deleting", "设备正在删除，请稍后重试。", {"target": name})
        if before is None or _identity(before) == _identity(after):
            return
        plan = self.describe(name)
        if plan["blockers"] or plan["closeable_sessions"]:
            raise RemoteError("target_in_use", "设备仍有活动连接或未核实的任务，请处理列出的项目。", plan)
        if plan["unknown_records"] and name not in self.acknowledged_unknown:
            raise RemoteError("target_delete_confirmation_required", "普通操作结果未知；请在删除预览中确认保留未知记录并移除配置。", plan)

    @staticmethod
    def cleanup_error(name, cleanup, exc, kind="local_resources", identifier=None):
        if isinstance(exc, RemoteError):
            if "cache_cleanup" in exc.details:
                cleanup["files"] = exc.details["cache_cleanup"]
            elif "cleanup" in exc.details:
                cleanup["files"] = exc.details["cleanup"].get("files", cleanup["files"])
        return RemoteError("target_cleanup_incomplete", "本地资源尚未确认清理完成；设备配置保留，请重新检查后重试。",
                           {"name": name, "removed": False, "cleanup": cleanup,
                            "errors": [{"kind": kind, "id": identifier,
                                        "code": getattr(exc, "code", "local_cleanup_failed"),
                                        "message": "本地资源清理未完成，已完成部分不会重复执行。"}]})

    def prepare_removal(self, name, before):
        """Synchronous hook for remove/import/restore after all mutation guards."""
        self._guard_identity_change(name, before, None)
        plan = self.describe(name)
        cleanup = {"local_complete": False, "target_generation": self.current(name),
                   "closed_connections": [], "runtime_released": {},
                   "files": plan["cleanup_preview"]["files"], "retained": _retained_resources()}
        try:
            from .console_files import ensure_console_files
            cleanup["files"] = ensure_console_files(self.manager).cleanup_target(
                name, cleanup["target_generation"], expected_plan=plan["cleanup_preview"]["files"]["plan_id"])
        except Exception as exc:
            raise self.cleanup_error(name, cleanup, exc) from exc
        return cleanup

    def complete_removal(self, name, cleanup):
        """Release pause controls only after durable device removal succeeds."""
        cleanup["runtime_released"].update(self.manager.testing.release_target_runtime(name, cleanup["target_generation"]))
        probes = self.manager.console.administration.probes
        stale = [key for key, probe in probes.items() if probe.get("name") == name]
        for key in stale:
            probes.pop(key, None)
        cleanup["runtime_released"]["hostkey_probes"] = len(stale)
        cleanup["local_complete"] = True

    async def delete(self, params):
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise RemoteError("invalid_name", "请选择要删除的设备。")
        dry_run = params.get("dry_run", True)
        close_sessions = params.get("close_sessions", False)
        acknowledge_unknown = params.get("acknowledge_unknown", False)
        if any(type(value) is not bool for value in (dry_run, close_sessions, acknowledge_unknown)):
            raise RemoteError("invalid_argument", "Deletion options must be boolean")
        with self.config.lock:
            plan = self.describe(name)
            if params.get("expected_revision") != plan["revision"]:
                raise RemoteError("config_conflict", "配置已更新，请重新查看删除预览。", {"revision": plan["revision"]})
            if dry_run:
                return plan
            if params.get("plan_id") is not None and params["plan_id"] != plan["plan_id"]:
                raise RemoteError("target_delete_plan_changed", "设备活动发生变化，请重新查看删除预览。", plan)
            if plan["blockers"]:
                raise RemoteError("target_in_use", "请先处理设备上的运行任务或待核实结果。", plan)
            if plan["unknown_records"] and (not acknowledge_unknown or not params.get("plan_id")):
                raise RemoteError("target_delete_confirmation_required", "请确认仅移除设备配置并保留未知结果，远端进程不会因此终止。", plan)
            if plan["closeable_sessions"] and (not close_sessions or not params.get("plan_id")):
                raise RemoteError("target_in_use", "删除前需要明确关闭预览中列出的终端连接。", plan)
            generation = self.current(name)
            self.deleting.add(name)
        cleanup = {"local_complete": False, "closed_connections": [], "runtime_released": {},
                   "files": plan["cleanup_preview"]["files"], "retained": _retained_resources()}
        def incomplete(exc, kind, identifier=None):
            return self.cleanup_error(name, cleanup, exc, kind, identifier)
        try:
            await self.manager.monitoring.cancel(generation)
            for item in plan["closeable_sessions"]:
                session = self.manager.sessions.get(item["id"])
                if not session:
                    continue
                # Explicit deletion authorizes closing only these reviewed
                # terminals, independent of a stale/expired input lease.
                try:
                    self.manager.testing.guard_session(item["id"], "close", developer=True)
                    closed = await self.manager.close_session_resources(session, "close_for_device_delete")
                    cleanup["closed_connections"].append({"id": item["id"], "forced": closed["forced"]})
                    for key, count in closed["runtime_released"].items():
                        cleanup["runtime_released"][key] = cleanup["runtime_released"].get(key, 0) + count
                except Exception as exc:
                    raise incomplete(exc, "connection", item["id"]) from exc
            with self.config.lock:
                if self.current(name, allow_deleting=True) != generation:
                    raise RemoteError("target_delete_plan_changed", "设备身份已改变，请重新查看删除预览。")
                fresh = self.describe(name)
                if (fresh["blockers"] or fresh["closeable_sessions"] or fresh["revision"] != plan["revision"]
                        or fresh["unknown_records"] != plan["unknown_records"]
                        or fresh["cleanup_preview"]["files"]["plan_id"] != plan["cleanup_preview"]["files"]["plan_id"]):
                    raise RemoteError("target_delete_plan_changed", "设备状态已改变；已关闭的终端不会自动重开，请重新查看删除预览。", fresh)
                self.deleting.remove(name)
                if acknowledge_unknown:
                    self.acknowledged_unknown.add(name)
                def transform(document):
                    del document["targets"][name]
                    return document
                try:
                    result = self.manager.console.administration._transaction(
                        "target.delete", transform, plan["revision"], False, name=name)
                except RemoteError as exc:
                    if exc.code == "target_cleanup_incomplete":
                        raise incomplete(exc, "local_resources") from exc
                    raise
                removed_cleanup = result["removed_target_cleanup"][name]
                cleanup["files"] = removed_cleanup["files"]
                cleanup["runtime_released"].update(removed_cleanup["runtime_released"])
                cleanup["local_complete"] = True
                return {**plan, **result, "dry_run": False, "removed": True, "config": None,
                        "closed_sessions": [s["id"] for s in plan["closeable_sessions"]], "cleanup": cleanup}
        finally:
            self.deleting.discard(name)
            self.acknowledged_unknown.discard(name)

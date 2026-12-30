"""Durable, agent-first interactive test runs on the manager's single-reader sessions.

Local durability is not a promise that a disconnected device kept running. Unknown
runs retain their resource claims until positive evidence or explicit resolution.
"""
from __future__ import annotations

import asyncio
import copy
from contextlib import contextmanager
from contextvars import ContextVar
import json
import shutil
import sqlite3
import time
import uuid
import xml.etree.ElementTree as ET

import regex

from .config import atomic_json
from .errors import RemoteError
from .rpc_dispatch import call_handler
from .session_identity import REQUEST_SOURCE, caller_scope, request_actor, session_source
from .testing_models import (DEFAULT_SETTINGS, fingerprint, is_loopback, parameter_values,
                             render_command, runnable_targets, validate_config, validate_definition)
from .testing_evidence import Archive, Normalizer, ResultParser, replay


_INTERNAL = ContextVar("remote_mng_testing_internal", default=False)
_LIVE = {"queued", "running", "needs_attention"}
_FINISHED = {"completed", "cancelled", "rejected"}


def _without_auth(value):
    auth_fields = {"password_ref", "password_env", "passphrase_ref", "passphrase_env",
                   "username_ref", "username_env", "send_ref", "send_env", "client_keys"}
    if isinstance(value, dict):
        return {key: _without_auth(item) for key, item in value.items() if key not in auth_fields}
    if isinstance(value, list):
        return [_without_auth(item) for item in value]
    return value


def _target_snapshot(value):
    return fingerprint(_without_auth(value))


class Testing:
    def __init__(self, manager):
        self.manager = manager
        self.db = manager.store.db
        self.root = manager.config.home / "testing" / "runs"
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db.execute("CREATE TABLE IF NOT EXISTS testing_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        row = self.db.execute("SELECT value FROM testing_meta WHERE key='schema'").fetchone()
        if row and row[0] != "1":
            raise RemoteError("testing_schema_incompatible", "This program cannot read the saved testing schema")
        self.db.execute("INSERT OR IGNORE INTO testing_meta VALUES ('schema','1')")
        self.db.execute("""CREATE TABLE IF NOT EXISTS testing_runs (
            id TEXT PRIMARY KEY, target TEXT NOT NULL, request_id TEXT NOT NULL,
            fingerprint TEXT NOT NULL, data TEXT NOT NULL, UNIQUE(target,request_id))""")
        self.db.execute("CREATE TABLE IF NOT EXISTS testing_claims (resource TEXT PRIMARY KEY, run_id TEXT NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS testing_events (seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, data TEXT NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS testing_controls (target TEXT PRIMARY KEY, data TEXT NOT NULL)")
        self.db.execute("CREATE INDEX IF NOT EXISTS testing_state ON testing_runs(json_extract(data,'$.state'))")
        self.db.execute("CREATE INDEX IF NOT EXISTS testing_held ON testing_runs(json_extract(data,'$.resource_held'))")
        self.db.execute("""CREATE INDEX IF NOT EXISTS testing_comparisons ON testing_runs
            (target,json_extract(data,'$.test'),json_extract(data,'$.definition_version'),json_extract(data,'$.state'))""")
        self.db.execute("CREATE INDEX IF NOT EXISTS testing_event_run ON testing_events(run_id,seq)")
        self.db.execute("CREATE TABLE IF NOT EXISTS testing_history_dirty (id TEXT PRIMARY KEY)")
        # Old binaries may still update either side independently after a rollback.
        # Track changed identities transactionally, instead of comparing all archived runs at startup.
        for table, event, row in (("records", "DELETE", "OLD"), ("records", "UPDATE", "NEW"), ("records", "INSERT", "NEW"),
                                  ("testing_runs", "INSERT", "NEW"), ("testing_runs", "UPDATE", "NEW")):
            guard = f"WHEN {row}.kind='test_run'" if table == "records" else ""
            self.db.execute(f"""CREATE TRIGGER IF NOT EXISTS history_dirty_{table}_{event} AFTER {event} ON {table}
                               {guard} BEGIN INSERT INTO testing_history_dirty VALUES ({row}.id)
                               ON CONFLICT(id) DO NOTHING; END""")
        if not self.db.execute("SELECT 1 FROM testing_meta WHERE key='history_index_v1'").fetchone():
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO testing_history_dirty SELECT id FROM testing_runs")
                self.db.execute("INSERT INTO testing_meta VALUES ('history_index_v1','1')")
        self.db.commit()
        self.sessions = {}
        self.session_bindings = {}
        self.retired_sessions = set()
        self.reconciling = {}
        self.active = {}
        self.parsers = {}
        self.normalizers = {}
        self.archives = {}
        self.raw_sources = set()
        self.events = {}
        self.workers = {}
        self.scheduler = None
        self.closed = False
        # Only an interrupted older installation can have two uncertain runs
        # claiming the same resource. Keep both visible until explicitly settled.
        self._overlapping_runs = {}
        self._recover_runs()

    def _recover_runs(self):
        runs = [json.loads(row[0]) for row in self.db.execute("""SELECT data FROM testing_runs WHERE id IN (
            SELECT id FROM testing_history_dirty UNION SELECT run_id FROM testing_claims
            UNION SELECT id FROM testing_runs WHERE json_extract(data,'$.state') IN ('queued','running','needs_attention')
            UNION SELECT id FROM testing_runs WHERE json_extract(data,'$.resource_held')=1) ORDER BY rowid""")]
        owners = {}
        for resource, id in self.db.execute("SELECT resource,run_id FROM testing_claims"):
            owners.setdefault(id, set()).add(resource)
        incomplete_terminals = set()
        for run in runs:
            held = run.get("resource_held") or run["id"] in owners
            if (held and run["state"] in _FINISHED and self._may_have_sent(run)
                    and run.get("log_incomplete") and not run.get("resolved_at")):
                # An old worker could persist a cancellation/completion before
                # reporting the final evidence write failure and retaining ownership.
                run.update(state="needs_attention", reason="test_log_incomplete", verdict="unknown")
                incomplete_terminals.add(run["id"])
            unsent_queue = run["state"] == "queued" and not self._may_have_sent(run)
            if held and (unsent_queue or run["state"] in _FINISHED):
                self._save(run, release=True)
        for run in runs:
            if run.get("target_snapshot_format") != 2:
                try:
                    cfg = self.manager.config.target(run["target"])
                except RemoteError:
                    cfg = None
                if cfg is not None and run.get("target_snapshot") == fingerprint(cfg):
                    run.update(target_snapshot=_target_snapshot(cfg), target_snapshot_format=2,
                               target_generation=self.manager.lifecycle.current(run["target"]))
                    self.db.execute("UPDATE testing_runs SET data=? WHERE id=?", (json.dumps(run), run["id"]))
                    self.db.commit()
            possible_send = self._may_have_sent(run)
            interrupted = run["state"] == "running" or (run["state"] == "queued" and possible_send)
            needs_claims = run["state"] == "needs_attention" and (
                possible_send or run.get("started_at") or run.get("resource_held") or run["id"] in owners)
            if interrupted or needs_claims:
                if self._conflicts(run["resources"], run["id"]):
                    self._overlapping_runs[run["id"]] = set(run["resources"])
                with self.db:
                    missing = set(run["resources"]).difference(owners.get(run["id"], ()))
                    self.db.executemany("INSERT INTO testing_claims VALUES (?,?) ON CONFLICT(resource) DO NOTHING",
                                        ((resource, run["id"]) for resource in missing))
                    if interrupted:
                        run.update(state="needs_attention", reason="local_manager_restarted", verdict="unknown")
                    if interrupted or not run.get("resource_held") or run["id"] in incomplete_terminals:
                        run["resource_held"] = True
                        self._write_run(run)
                if interrupted:
                    self._event(run, "state_changed", reason=run["reason"])
            if run["state"] in _LIVE and not self._control(run["target"])["paused"]:
                self._pause(run["target"], "local_manager_restarted")
        self._restore_operation_history(runs)

    def _restore_operation_history(self, runs):
        # Older releases committed the test row before its normal operation record.
        records = {id: json.loads(raw) for id, raw in self.db.execute("""SELECT id,data FROM records
            WHERE kind='test_run' AND id IN (SELECT value FROM json_each(?))""", (json.dumps([r["id"] for r in runs]),))}
        with self.db:
            for run in runs:
                existing = records.get(run["id"], {})
                expected = self._operation_record(run)
                if not expected.get("target_generation"):
                    expected["target_generation"] = existing.get("target_generation") or "unbound-" + run["id"]
                if existing.get("status") == run["state"] and all(
                        existing.get(key) == value for key, value in expected.items()):
                    continue
                if existing and existing.get("target_generation") != expected["target_generation"]:
                    # Store preserves the generation of an existing record. Replace
                    # this derived row inside the same transaction when it is wrong.
                    self.db.execute("DELETE FROM records WHERE id=? AND kind='test_run'", (run["id"],))
                self.manager.store.write_record({**existing, **expected})
            self.db.execute("DELETE FROM testing_history_dirty")

    @staticmethod
    def is_internal():
        return _INTERNAL.get()

    @contextmanager
    def internal(self):
        token = _INTERNAL.set(True)
        try:
            yield
        finally:
            _INTERNAL.reset(token)

    def _document(self):
        return self.manager.config.read().get("testing", {"devices": {}, "definitions": {}, "settings": DEFAULT_SETTINGS.copy()})

    def config_get(self):
        full = self.manager.config.read()
        return {"revision": self.manager.config._revision(full),
                "config": copy.deepcopy(full.get("testing", {"devices": {}, "definitions": {}, "settings": DEFAULT_SETTINGS})),
                "runnable_targets": runnable_targets(full), **self.snapshot()}

    async def call(self, method, params=None):
        methods = {"test.config.get": self.config_get, "test.config.put": self.configure,
                   "test.configure": self.configure, "test.catalog": self.catalog,
                   "test.preflight": self.preflight, "test.preview": self.preflight,
                   "test.run": self.submit, "test.submit": self.submit, "test.list": self.list,
                   "test.get": self.get, "test.request.get": self.get_request,
                   "test.logs": self.logs, "test.cancel": self.cancel,
                   "test.reconcile": self.reconcile, "test.resolve": self.resolve,
                   "test.pause": self.pause, "test.resume": self.resume,
                   "test.replay": self.replay, "test.report": self.report, "test.cleanup": self.cleanup}
        if method not in methods or not isinstance(params or {}, dict):
            raise RemoteError("invalid_params", "Unknown testing method or invalid parameters")
        return await call_handler(method, methods[method], params or {})

    def configure(self, config, expected_revision, dry_run=True):
        if type(dry_run) is not bool:
            raise RemoteError("invalid_params", "dry_run must be a boolean")
        with self.manager.config.lock:
            current = self.manager.config.read()
            revision = self.manager.config._revision(current)
            if not expected_revision or expected_revision != revision:
                raise RemoteError("config_conflict", "Configuration changed; refresh and review before saving", {"revision": revision})
            parsed = validate_config(config, self.manager)
            after = {**current, "testing": parsed}
            self.guard_config_change(current, after)
            changed = current.get("testing") != parsed
            if changed and not dry_run:
                directory = self.manager.config.home / "config-backups"
                directory.mkdir(exist_ok=True, mode=0o700)
                atomic_json(directory / (str(time.time_ns()) + ".json"), current)
                atomic_json(self.manager.config.path, after)
                revision = self.manager.config._revision(after)
            return {"revision": revision, "config": parsed, "dry_run": dry_run, "changed": changed,
                    "diff": [] if not changed else [{"field": "testing", "before": current.get("testing"), "after": parsed}]}

    def _active_run_ids(self, target=None, generation=None):
        sql = """SELECT id FROM testing_runs WHERE
            (json_extract(data,'$.state') IN ('queued','running','needs_attention') OR json_extract(data,'$.resource_held')=1)"""
        args = []
        if target is not None:
            sql += " AND target=?"
            args.append(target)
        if generation is not None:
            sql += " AND json_extract(data,'$.target_generation')=?"
            args.append(generation)
        return [id for id, in self.db.execute(sql + " ORDER BY rowid", args)]

    def _get(self, id, expected_state=None):
        row = self.db.execute("SELECT data FROM testing_runs WHERE id=?", (id,)).fetchone()
        if row is None:
            raise RemoteError("test_not_found", "Unknown interactive test run")
        run = json.loads(row[0])
        if expected_state is not None and run["state"] != expected_state:
            raise RemoteError("test_state_changed", "Refresh the test and review its current state before acting",
                              {"id": id, "state": run["state"]})
        return run

    @staticmethod
    def _may_have_sent(run):
        return bool(run.get("sent_at") or run.get("written") or run.get("device_started")
                    or run.get("phase") in {"sending", "observing"})

    @staticmethod
    def _operation_record(run):
        return {"id": run["id"], "kind": "test_run", "target": run["target"], "test": run["test"],
                "state": run["state"], "verdict": run["verdict"], "created_at": run["created_at"],
                "target_generation": run.get("target_generation"), "reason": run.get("reason"),
                "log_incomplete": run.get("log_incomplete", False)}

    def _write_run(self, run):
        run["updated_at"] = time.time()
        self.db.execute("UPDATE testing_runs SET data=? WHERE id=?", (json.dumps(run, ensure_ascii=False), run["id"]))
        record = self._operation_record(run)
        if not record["target_generation"]:
            record["target_generation"] = "unbound-" + run["id"]
        self.manager.store.write_record(record)
        self.db.execute("DELETE FROM testing_history_dirty WHERE id=?", (run["id"],))

    def _save(self, run, *, release=False, event=None, pause_reason=None):
        with self.db:
            if event is not None:
                self.db.execute("INSERT INTO testing_events(run_id,data) VALUES (?,?)",
                                (run["id"], json.dumps(event, ensure_ascii=False)))
            if release:
                self.db.execute("DELETE FROM testing_claims WHERE run_id=?", (run["id"],))
                for other, resources in self._overlapping_runs.items():
                    if other != run["id"]:
                        self.db.executemany("INSERT INTO testing_claims VALUES (?,?) ON CONFLICT(resource) DO NOTHING",
                                            ((resource, other) for resource in resources.intersection(run["resources"])))
                run["resource_held"] = False
            self._write_run(run)
            if pause_reason:
                self._write_pause(run["target"], pause_reason)
        if release:
            self._overlapping_runs.pop(run["id"], None)
        return run

    def _event(self, run, event, *, pause_reason=None, **details):
        value = {"time": time.time(), "event": event, "state": run["state"], "verdict": run["verdict"], **details}
        try:
            size = self._archive(run).append("events", json.dumps(value, ensure_ascii=False) + "\n")
            run.setdefault("log_sizes", {})["events"] = size
        except (OSError, RemoteError) as exc:
            run["log_incomplete"] = True
            if run.get("reason") not in {"cancelled_before_send", "manually_released"} and run["state"] != "rejected":
                run.update(state="needs_attention", reason=exc.code if isinstance(exc, RemoteError) else "test_archive_write",
                           verdict="unknown" if run.get("sent_at") else "not_evaluated", phase="unconfirmed")
            self._save(run, release=run["state"] in _FINISHED, event=value,
                       pause_reason=pause_reason or run.get("reason") or "test_log_incomplete")
            if run["id"] in self.events:
                self.events[run["id"]].set()
        else:
            self._save(run, release=run["state"] in _FINISHED, event=value, pause_reason=pause_reason)

    def _change(self, run, state, reason=None, *, pause_reason=None, **fields):
        run.update(state=state, reason=reason, **fields)
        self._event(run, "state_changed", reason=reason, pause_reason=pause_reason)
        event = self.events.get(run["id"])
        if event:
            event.set()
        return run

    def _archive(self, run):
        if run["id"] not in self.archives:
            settings = run.get("storage", DEFAULT_SETTINGS)
            self.archives[run["id"]] = Archive(self.root, run["id"], settings["archive_max_bytes"], settings["min_free_bytes"])
        return self.archives[run["id"]]

    def _control(self, target):
        row = self.db.execute("SELECT data FROM testing_controls WHERE target=?", (target,)).fetchone()
        return json.loads(row[0]) if row else {"paused": False, "reason": None}

    def _write_pause(self, target, reason):
        self.db.execute("INSERT OR REPLACE INTO testing_controls VALUES (?,?)",
                        (target, json.dumps({"paused": True, "reason": reason})))

    def _pause(self, target, reason):
        with self.db:
            self._write_pause(target, reason)

    def _resources(self, target, device=None):
        cfg = self.manager.config.target(target)
        device = device or self._document().get("devices", {}).get(target, {})
        return self.resource_keys(target, cfg, device)

    @staticmethod
    def resource_keys(target, cfg, device):
        protocol = cfg.get("protocol", "ssh")
        endpoint = fingerprint([protocol, cfg["host"].lower(), cfg.get("port") or (22 if protocol == "ssh" else 23)])[:24]
        return sorted(set(["target:" + target, "endpoint:" + endpoint] + ["resource:" + key for key in device.get("resources", [])]))

    def claimed_resources(self):
        claims = {}
        for resource, run in self.db.execute("SELECT resource,run_id FROM testing_claims"):
            claims.setdefault(resource, set()).add(run)
        for run, resources in self._overlapping_runs.items():
            for resource in resources:
                claims.setdefault(resource, set()).add(run)
        return claims

    def _resource_owners(self, targets, devices):
        """Resolve shared endpoints once for a whole device-directory snapshot."""
        keys = {name: self.resource_keys(name, cfg, devices.get(name, {})) for name, cfg in targets.items()}
        owners = {}
        for order, (name, device) in enumerate(devices.items()):
            if device.get("enabled", True):
                for key in keys.get(name, ()):
                    owners.setdefault(key, (order, device))
        managed = {}
        for name, resources in keys.items():
            if name in devices and devices[name].get("enabled", True):
                managed[name] = devices[name]
                continue
            owner = min((owners[key] for key in resources if key in owners), key=lambda pair: pair[0], default=None)
            if owner:
                managed[name] = owner[1]
        return keys, managed

    def monitor_resources(self, targets, devices):
        keys, managed = self._resource_owners(targets, devices)
        for name, owner in managed.items():
            if owner is not devices.get(name):
                keys[name] = self.resource_keys(name, targets[name], owner)
        return keys

    def managed_targets(self, settings):
        devices = settings.get("testing", {}).get("devices", {})
        if not devices:
            return set()
        _, managed = self._resource_owners(settings.get("targets", {}), devices)
        return set(managed)

    def _managed_device(self, target):
        """An unlabelled alias is not permission to bypass a managed endpoint."""
        devices = self._document().get("devices", {})
        own = devices.get(target)
        if own and own.get("enabled", True):
            return own
        resources = set(self._resources(target))
        for name, device in devices.items():
            if not device.get("enabled", True):
                continue
            try:
                if resources & set(self._resources(name, device)):
                    return device
            except RemoteError:
                continue
        return None

    def _conflicts(self, resources, excluding=None):
        owners = {row[0] for resource in resources
                       for row in self.db.execute("SELECT run_id FROM testing_claims WHERE resource=?", (resource,))
                       if row[0] != excluding}
        owners.update(id for id, keys in self._overlapping_runs.items() if id != excluding and keys.intersection(resources))
        return sorted(owners)

    def _start(self, run):
        if self._conflicts(run["resources"], run["id"]):
            return False
        try:
            with self.db:
                self.db.executemany("INSERT INTO testing_claims VALUES (?,?)", ((key, run["id"]) for key in run["resources"]))
                run.update(state="running", phase="preparing", started_at=time.time(), resource_held=True)
                self._write_run(run)
        except sqlite3.IntegrityError as exc:
            if exc.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_PRIMARYKEY:
                return False
            raise
        self._event(run, "state_changed", reason=None)
        return True

    def snapshot(self):
        counts = dict(self.db.execute("""SELECT json_extract(data,'$.state'),count(*) FROM testing_runs
            WHERE json_extract(data,'$.state') IN ('running','queued','needs_attention') GROUP BY json_extract(data,'$.state')"""))
        return {"testing": {state: counts.get(state, 0) for state in ("running", "queued", "needs_attention")},
                "controls": {row[0]: json.loads(row[1]) for row in self.db.execute("SELECT target,data FROM testing_controls")}}

    def _public(self, run, *, controls=None, claims=None):
        value = {key: copy.deepcopy(item) for key, item in run.items()
                 if key not in {"definition", "profile_snapshot", "target_snapshot", "storage", "fingerprint"}}
        if title := self.manager.lifecycle.names.labels().get(run.get("target_generation")):
            value["target_display_name"] = title
        value["control"] = (self._control(run["target"]) if controls is None
                            else controls.get(run["target"], {"paused": False, "reason": None}))
        value["blocked_by"] = []
        if run["state"] == "queued":
            if claims is None:
                value["blocked_by"] = self._conflicts(run["resources"], run["id"])
            else:
                owners = {claims[key] for key in run["resources"] if key in claims}
                owners.update(id for id, keys in self._overlapping_runs.items() if keys.intersection(run["resources"]))
                value["blocked_by"] = sorted(owners - {run["id"]})
        value["connection_state"] = ("connected" if run.get("session_id") in self.manager.sessions else "disconnected")
        value["advice"] = ("Query this same run ID; do not replay the test. Verify device state before releasing resources."
                           if run["state"] == "needs_attention" else "Execution and evidence are managed by the local daemon.")
        return value

    def get(self, id):
        return self._public(self._get(id))

    def _request_run(self, target, request_id):
        if not isinstance(request_id, str) or not 1 <= len(request_id) <= 200 or any(ord(c) < 32 for c in request_id):
            raise RemoteError("invalid_request_id", "A stable request ID of 1..200 characters is required")
        if not isinstance(target, str) or not target:
            raise RemoteError("invalid_params", "An original target name is required")
        row = self.db.execute("SELECT data FROM testing_runs WHERE target=? AND request_id=?",
                              (target, request_id)).fetchone()
        return json.loads(row[0]) if row else None

    def get_request(self, target, request_id):
        run = self._request_run(target, request_id)
        if run is None:
            raise RemoteError("not_found", "No local receipt yet for this target and request ID; keep the result unknown",
                              {"target": target, "request_id": request_id})
        return self._public(run)

    def list(self, target=None, limit=100, cursor=None, query="", state="all"):
        if type(limit) is not int or not 1 <= limit <= 1000 or (cursor is not None and (type(cursor) is not int or not 0 < cursor < 2**63)):
            raise RemoteError("invalid_params", "Invalid test history page")
        if not isinstance(query, str) or len(query) > 256 or state not in ("all", "active", "attention", "completed"):
            raise RemoteError("invalid_params", "Invalid test history filter")
        conditions, args = [], []
        if target is not None:
            conditions.append("target=?")
            args.append(target)
        if cursor is not None:
            conditions.append("rowid < ?")
            args.append(cursor)
        if query:
            matches = self.manager.lifecycle.names.matching_generations(query)
            conditions.append("""(instr(lower(id),lower(?)) OR instr(lower(target),lower(?))
                OR instr(lower(json_extract(data,'$.test')),lower(?)) OR instr(lower(request_id),lower(?))
                OR instr(strftime('%Y-%m-%d',json_extract(data,'$.created_at'),'unixepoch','localtime'),?)
                OR json_extract(data,'$.target_generation') IN (SELECT value FROM json_each(?)))""")
            args.extend([query] * 5 + [json.dumps(matches)])
        if state != "all":
            conditions.append({"active": "json_extract(data,'$.state') IN ('queued','running')",
                               "attention": "(json_extract(data,'$.state')='needs_attention' OR json_extract(data,'$.verdict')='unknown')",
                               "completed": "json_extract(data,'$.state') IN ('completed','cancelled','rejected')"}[state])
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        rows = self.db.execute("SELECT rowid,data FROM testing_runs" + where + " ORDER BY rowid DESC LIMIT ?",
                               (*args, limit + 1)).fetchall()
        page = [json.loads(raw) for _, raw in rows[:limit]]
        targets = list({run["target"] for run in page})
        resources = list({key for run in page if run["state"] == "queued" for key in run["resources"]})
        controls = {name: json.loads(raw) for name, raw in self.db.execute("""SELECT target,data FROM testing_controls
            WHERE target IN (SELECT value FROM json_each(?))""", (json.dumps(targets),))}
        claims = dict(self.db.execute("""SELECT resource,run_id FROM testing_claims
            WHERE resource IN (SELECT value FROM json_each(?))""", (json.dumps(resources),)))
        return {"runs": [self._public(run, controls=controls, claims=claims) for run in page],
                "next_cursor": rows[limit - 1][0] if len(rows) > limit else None}

    def catalog(self, target=None):
        with self.manager.config.lock:
            full = self.manager.config.read()
            doc = full.get("testing", {})
            registry = self.manager.lifecycle
            labels = registry.names.labels()
            generations = registry.generations_for(full.get("targets", {}), reconcile=False) if labels else {}
        candidates = runnable_targets(full)
        tests = [{"name": name, **definition, "runnable_targets": candidates[name]}
                 for name, definition in doc.get("definitions", {}).items()
                 if target is None or target in definition.get("allowed_targets", [])]
        devices = [{"target": name, **device, "control": self._control(name),
                    "session_id": self.sessions.get(name),
                    "state": "connected" if self.sessions.get(name) in self.manager.sessions else "disconnected"}
                   for name, device in doc.get("devices", {}).items() if target is None or target == name]
        for row in devices:
            if title := labels.get(generations.get(row["target"])):
                row["display_name"] = title
        return {"revision": self.manager.config._revision(full), "tests": tests, "devices": devices}

    def preflight(self, target=None, test=None, parameters=None):
        if any(v is not None and (not isinstance(v, str) or not v) for v in (target, test)):
            raise RemoteError("invalid_params", "请选择有效的设备与测试。")
        full = self.manager.config.read()
        doc = full.get("testing", {})
        # Only resolve missing read-only inputs. Submission always requires this exact pair.
        if target is None or test is None:
            choices = [(name, rule) for rule, names in runnable_targets(full, only=target).items()
                       if test in (None, rule) for name in names]
            if len(choices) != 1:
                raise RemoteError("test_selection_required", "请指定测试设备和项目。" if choices else "没有匹配的可运行测试。",
                                  {"targets": sorted({name for name, _ in choices}),
                                   "tests": sorted({rule for _, rule in choices}), "business_input": "not_sent"})
            target, test = choices[0]
        device = doc.get("devices", {}).get(target)
        definition = doc.get("definitions", {}).get(test)
        if not device or not definition:
            raise RemoteError("test_not_configured", "Choose a configured testing device and test definition")
        definition = validate_definition(definition)
        values = parameter_values(definition, parameters if parameters is not None else {})
        cfg = self.manager.config.target(target, "session")
        profile = self.manager.config.profile(device["profile"])
        blockers = []
        if not device.get("enabled", True) or not definition["enabled"]:
            blockers.append("disabled")
        if target not in definition["allowed_targets"]:
            blockers.append("target_not_allowed")
        if definition["validation"] == "unverified":
            blockers.append("definition_unverified")
        if definition["validation"] == "simulator" and not is_loopback(cfg):
            blockers.append("simulator_requires_loopback")
        if definition["risk"] == "high":
            blockers.append("high_risk_not_supported")
        if not profile.get("prompt"):
            blockers.append("missing_frontend_prompt")
        settings = {**DEFAULT_SETTINGS, **doc.get("settings", {})}
        if shutil.disk_usage(self.root).free < settings["min_free_bytes"]:
            blockers.append("archive_space")
        return {"target": target, "test": test, "parameters": values, "allowed": not blockers, "ready": not blockers,
                "revision": self.manager.config._revision(full),
                # A saved board outlives edits to unrelated devices. Only its actual
                # test setup belongs in the durable binding. Dispatch still requires
                # the exact current configuration revision from the fresh preflight.
                "binding_revision": fingerprint([target, cfg, device, profile, definition, settings]),
                "blockers": blockers, "resources": self._resources(target, device),
                "blocked_by": self._conflicts(self._resources(target, device)), "control": self._control(target),
                "command_preview": render_command(definition["command"], values, "RUN_ID"),
                "definition_version": fingerprint(definition), "validation": definition["validation"],
                "notice": "Local validation only; no device connection or command has been made."}

    def submit(self, target, test, parameters, request_id, expected_revision=None):
        if not all(isinstance(v, str) and v for v in (target, test)):
            raise RemoteError("invalid_params", "提交时需要预检中的设备与测试。")
        run = self._request_run(target, request_id)
        if run:
            values = parameter_values(run["definition"], parameters if parameters is not None else {})
            if run["test"] != test or run["parameters"] != values:
                raise RemoteError("request_conflict", "This request ID already describes a different test or parameters", {"id": run["id"]})
            # A changed catalog must not turn retrying an old ID into executing new code.
            return self._public(run)
        if expected_revision is not None and expected_revision != self.manager.config._revision(self.manager.config.read()):
            raise RemoteError("config_conflict", "Configuration changed after preview; preview the test again")
        preview = self.preflight(target, test, parameters)
        if not preview["allowed"]:
            raise RemoteError("test_not_allowed", "The test is not approved for this device", preview)
        self.manager.boards.guard_write(preview["resources"])
        doc = self._document()
        storage = {**DEFAULT_SETTINGS, **doc.get("settings", {})}
        if self.db.execute("SELECT count(*) FROM testing_runs WHERE json_extract(data,'$.state')='queued'").fetchone()[0] >= storage["max_queue"]:
            raise RemoteError("test_queue_full", "The pending test queue is full")
        definition = validate_definition(doc["definitions"][test])
        id = uuid.uuid4().hex
        run = {"id": id, "target": target, "test": test, "request_id": request_id, "created_by": request_actor(),
               "parameters": preview["parameters"], "definition": definition,
               "definition_version": preview["definition_version"], "parser_version": definition["parser_version"],
               "validation": definition["validation"], "profile_snapshot": self.manager.config.profile(doc["devices"][target]["profile"]),
               "target_snapshot": _target_snapshot(self.manager.config.target(target)), "target_snapshot_format": 2,
               "target_generation": self.manager.lifecycle.current(target), "resources": preview["resources"],
               "state": "queued", "verdict": "not_evaluated", "phase": "accepted", "resource_held": False,
               "created_at": time.time(), "storage": storage, "log_incomplete": False, "evidence": [], "metrics": {},
               "raw_capture": {"source": "not_started", "lossless": False}}
        run["fingerprint"] = fingerprint([target, test, run["parameters"], run["definition_version"]])
        with self.db:
            self.db.execute("INSERT INTO testing_runs VALUES (?,?,?,?,?)", (id, target, request_id, run["fingerprint"], json.dumps(run)))
            self._write_run(run)
        self._event(run, "accepted")
        self._kick()
        return self._public(run)

    def _kick(self):
        if self.closed or (self.scheduler and not self.scheduler.done()):
            return
        self.scheduler = self.manager.launch(self._schedule())

    async def _schedule(self):
        await asyncio.sleep(0)
        for raw, in self.db.execute("SELECT data FROM testing_runs WHERE json_extract(data,'$.state')='queued' ORDER BY rowid").fetchall():
            run = json.loads(raw)
            if self.closed:
                break
            if run["state"] != "queued" or self._control(run["target"])["paused"] or self._conflicts(run["resources"]):
                continue
            if run["id"] in self.workers:
                continue
            if not self._start(run):
                continue
            if run.get("log_incomplete"):
                continue
            with caller_scope(run.get("created_by") or session_source()):
                task = self.manager.launch(self._execute(run["id"]))
            self.workers[run["id"]] = task
            def done(completed, id=run["id"]):
                self.workers.pop(id, None)
                self._kick()
            task.add_done_callback(done)

    async def _session(self, run, reconnect=False):
        self.manager.lifecycle.require(run["target"], run.get("target_generation"))
        id = self.sessions.get(run["target"])
        if id in self.manager.sessions and not reconnect:
            session = self.manager.sessions[id]
            if session.developer_hold:
                raise RemoteError("developer_control", "The developer must return control and explicitly resume tests")
            if id in self.retired_sessions:
                raise RemoteError("test_reconnect_required", "Close the resolved unknown frontend explicitly before starting another test", {"session_id": id})
            binding = self.session_bindings.get(id)
            expected = [run["target_snapshot"], fingerprint(run["profile_snapshot"])]
            if binding == expected:
                if not session.token:
                    with self.internal():
                        await self.manager.session_claim(session.id)
                return session
            # An idle cache must not silently apply a new definition to an old frontend.
            if id in self.active:
                raise RemoteError("test_configuration_changed", "The active frontend uses a different configuration")
            with self.internal():
                await self.manager.session_close(id, session.token)
            self.sessions = {key: value for key, value in self.sessions.items() if value != id}
        if run["target_snapshot"] != _target_snapshot(self.manager.config.target(run["target"])):
            raise RemoteError("test_configuration_changed", "Target configuration changed since submission")
        # A second name for the same endpoint is not a second physical device.
        for sid, session in list(self.manager.sessions.items()):
            record = self.manager.store.get(sid)
            try:
                shared = bool(set(self._resources(record["target"])) & set(run["resources"]))
            except RemoteError:
                shared = record.get("target") == run["target"]
            if not shared or sid == id:
                continue
            owned = sid in self.sessions.values()
            binding = self.session_bindings.get(sid)
            if owned and not session.developer_hold and sid not in self.active and sid not in self.retired_sessions:
                if binding == [run["target_snapshot"], fingerprint(run["profile_snapshot"])]:
                    if not session.token:
                        with self.internal():
                            await self.manager.session_claim(session.id)
                    self.sessions[run["target"]] = sid
                    return session
                endpoint_overlap = ({key for key in self._resources(record["target"]) if key.startswith("endpoint:")}
                                    & {key for key in run["resources"] if key.startswith("endpoint:")})
                if endpoint_overlap:
                    with self.internal():
                        await self.manager.session_close(sid, session.token)
                    self.sessions = {key: value for key, value in self.sessions.items() if value != sid}
                # An idle managed connection to another endpoint is not active work
                # on the shared hardware; the resource claim already serializes it.
                continue
            raise RemoteError("test_existing_session", "Close or explicitly hand over the existing device terminal before testing")
        with self.internal():
            opened = await self.manager.session_open(run["target"], profile=run["profile_snapshot"])
        session = self.manager.sessions[opened["id"]]
        observed = opened.get("profile_observation")
        if observed is not None and not observed.get("matched"):
            raise RemoteError("test_frontend_not_ready", "The configured application frontend was not observed")
        if not run["profile_snapshot"].get("enter"):
            observed = await self.manager.session_wait(session.id, run["profile_snapshot"]["prompt"], offset=0,
                                                       timeout=run["profile_snapshot"].get("timeout", 15), regex=True)
            if not observed.get("matched"):
                raise RemoteError("test_frontend_not_ready", "The application frontend is not ready")
        self.sessions[run["target"]] = session.id
        self.session_bindings[session.id] = [run["target_snapshot"], fingerprint(run["profile_snapshot"])]
        return session

    def _bind(self, run, session, restore=False):
        new_stream = run.get("session_id") != session.id
        self.active[session.id] = run["id"]
        run["session_id"] = session.id
        parser = self.parsers.get(run["id"])
        if parser is None:
            parser = ResultParser(run["definition"], run["id"])
            if restore:
                parser.started = run.get("device_started", False)
                parser.remote_id = run.get("remote_id")
                parser.evidence = list(run.get("evidence", []))
                parser.metrics = dict(run.get("metrics", {}))
                parser.cancel_requested = bool(run.get("cancel_request"))
            self.parsers[run["id"]] = parser
        if not restore or new_stream or run["id"] not in self.normalizers:
            self.normalizers[run["id"]] = Normalizer()
        self.events.setdefault(run["id"], asyncio.Event())
        self._save(run)

    async def _execute(self, id):
        attempted = False
        try:
            run = self._get(id)
            session = await self._session(run)
            run = self._get(id)
            if run["state"] != "running":
                return
            self._bind(run, session)
            command = render_command(run["definition"]["command"], run["parameters"], id)
            run.update(command=command, phase="sending", sent_at=time.time())
            self._save(run)  # Durable intent precedes the write: never infer safe replay after this point.
            self._event(run, "send_intent")
            if run.get("log_incomplete"):
                return
            attempted = True
            with self.internal():
                sent = await self.manager.session_write(session.id, command, session.token, newline=True)
            run = self._get(id)
            if run["state"] in _FINISHED:
                return
            run.update(written=True, phase="observing", session_cursor=sent["cursor"])
            self._save(run)
            deadline = time.monotonic() + run["definition"]["timeout_seconds"]
            next_query = time.monotonic() + run["definition"].get("poll_interval_seconds", 5)
            while not self.closed:
                run = self._get(id)
                parser = self.parsers[id]
                if parser.result is not None and run["state"] not in _FINISHED:
                    await self._settle(run, session)
                    return
                if run["state"] != "running":
                    return
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._change(run, "needs_attention", "test_timeout", verdict="unknown", phase="unconfirmed")
                    return
                interval = run["definition"].get("poll_interval_seconds", 5)
                polling = run["definition"]["mode"] == "async" and run["definition"].get("query_command") and parser.started
                if polling and time.monotonic() >= next_query:
                    query = render_command(run["definition"]["query_command"], run["parameters"], id, parser.remote_id)
                    self._event(run, "automatic_read_only_query")
                    if run.get("log_incomplete"):
                        self._change(run, "needs_attention", "test_log_incomplete", verdict="unknown")
                        return
                    with self.internal():
                        await self.manager.session_write(session.id, query, session.token, newline=True)
                    next_query = time.monotonic() + interval
                self.events[id].clear()
                try:
                    await asyncio.wait_for(self.events[id].wait(), min(remaining, max(.01, next_query - time.monotonic()) if polling else 5))
                except TimeoutError:
                    pass
        except asyncio.CancelledError:
            if not self.closed:
                run = self._get(id)
                if run["state"] not in _FINISHED:
                    self._change(run, "needs_attention", "observation_cancelled", verdict="unknown" if attempted else "not_evaluated")
            raise
        except Exception as exc:
            run = self._get(id)
            if run["state"] in _FINISHED:
                return
            code = exc.code if isinstance(exc, RemoteError) else "test_execution_error"
            self._change(run, "needs_attention", code, verdict="unknown" if attempted else "not_evaluated", phase="unconfirmed")

    def _ready(self, run):
        normalizer = self.normalizers.get(run["id"])
        if normalizer is None:
            return False
        try:
            return bool(regex.search(run["profile_snapshot"]["prompt"], normalizer.tail(), timeout=0.02))
        except (regex.error, TimeoutError):
            return False

    async def _settle(self, run, session):
        parser = self.parsers[run["id"]]
        deadline = time.monotonic() + run["profile_snapshot"].get("timeout", 15)
        # Sync commands must return the frontend after the result; async commands may
        # have returned it before their separately correlated completion event.
        while run["definition"]["mode"] == "sync" and not self._ready(run):
            current = self._get(run["id"])
            if current["state"] in _FINISHED:
                return
            if session.id not in self.manager.sessions or time.monotonic() >= deadline:
                self._change(current, "needs_attention", "test_frontend_not_ready",
                             verdict=parser.result if parser.result in {"pass", "fail"} else "unknown")
                return
            self.events[run["id"]].clear()
            try:
                await asyncio.wait_for(self.events[run["id"]].wait(), min(1, max(0.01, deadline - time.monotonic())))
            except TimeoutError:
                pass
        current = self._get(run["id"])
        if current["state"] in _FINISHED or current.get("reason") in {"developer_handoff", "test_archive_write", "test_archive_quota"}:
            return
        if current.get("log_incomplete"):
            self._change(current, "needs_attention", "test_log_incomplete", verdict="unknown")
            return
        final = "cancelled" if parser.result == "cancelled" else "completed"
        current.update(evidence=parser.evidence, metrics=parser.metrics, phase="finished", finished_at=time.time())
        self._change(current, final, verdict="not_evaluated" if final == "cancelled" else parser.result)
        if current.get("log_incomplete"):
            self._change(current, "needs_attention", "test_log_incomplete", verdict="unknown")
            return
        self.active.pop(session.id, None)
        self._kick()

    def feed_raw(self, id, data, metadata=None):
        run_id = self.active.get(id)
        if not run_id or not data:
            return
        run = self._get(run_id)
        self.raw_sources.add(run_id)
        try:
            self._archive(run).append("raw", data)
            run.setdefault("log_sizes", {})["raw"] = self._archive(run).size("raw")
            if run.get("raw_capture") != metadata:
                run["raw_capture"] = metadata or {"source": "terminal_application_bytes", "lossless": False}
            self._save(run)
        except (OSError, RemoteError) as exc:
            self._evidence_error(run, exc)

    def feed(self, id, text, raw=None):
        run_id = self.active.get(id)
        if not run_id or not text:
            return
        run = self._get(run_id)
        archive = self._archive(run)
        try:
            normalized_start = archive.size("normalized")
            raw_start = run.get("last_mapped_raw_offset", 0)
            if raw is not None:
                self.feed_raw(id, raw, {"source": "terminal_application_bytes", "lossless": False})
            elif run_id not in self.raw_sources:
                archive.append("raw", text)
                run["raw_capture"] = {"source": "redacted_utf8_transcript", "lossless": False,
                                      "notice": "This transport does not expose original application bytes"}
            parser = self.parsers[run_id]
            parse_allowed = run["state"] == "running" or (run["state"] == "needs_attention" and run.get("reason") in {
                "test_timeout", "connection_lost", "local_manager_restarted", "local_manager_stopped",
                "test_frontend_not_ready", "test_cancel_uncertain", "update_shutdown"})
            for line in self.normalizers[run_id].feed(text):
                start = archive.size("normalized")
                end = archive.append("normalized", line)
                event = parser.line(line, start, end) if parse_allowed and not run.get("log_incomplete") else None
                if event:
                    run.update(device_started=parser.started, remote_id=parser.remote_id,
                               evidence=parser.evidence, metrics=parser.metrics)
                    self._event(run, "device_" + event)
            run["last_output_at"] = time.time()
            run["metrics"] = parser.metrics
            normalized_end = archive.size("normalized")
            raw_end = archive.size("raw")
            run.setdefault("log_sizes", {}).update(raw=raw_end, normalized=normalized_end)
            if normalized_end > normalized_start:
                self._event(run, "capture_range", raw_start=raw_start, raw_end=raw_end,
                            normalized_start=normalized_start, normalized_end=normalized_end,
                            mapping="coarse_capture_interval_not_byte_equivalence")
                run["last_mapped_raw_offset"] = raw_end
            self._save(run)
            self.events[run_id].set()
            if parser.result is not None and run_id not in self.workers and parse_allowed and not self.closed:
                session = self.manager.sessions.get(id)
                if session:
                    task = self.manager.launch(self._settle(run, session))
                    self.workers[run_id] = task
                    def done(completed, rid=run_id):
                        self.workers.pop(rid, None)
                        self._kick()
                    task.add_done_callback(done)
        except (OSError, RemoteError) as exc:
            self._evidence_error(run, exc)

    def _evidence_error(self, run, exc):
        code = exc.code if isinstance(exc, RemoteError) else "test_archive_write"
        run["log_incomplete"] = True
        self._change(run, "needs_attention", code, verdict="unknown")
        self._pause(run["target"], code)

    def disconnected(self, id, reason="connection_lost"):
        run_id = self.active.get(id)
        if not run_id:
            return
        run = self._get(run_id)
        if run["state"] in {"running", "needs_attention"}:
            if getattr(self, "shutdown_update_id", None):
                reason = "update_shutdown"
            self._change(run, "needs_attention", reason, verdict="unknown")

    def handoff(self, id):
        try:
            target = self.manager.store.get(id).get("target")
            if target in self._document().get("devices", {}):
                self._pause(target, "developer_handoff")
        except RemoteError:
            pass
        run_id = self.active.get(id)
        if run_id:
            run = self._get(run_id)
            self._pause(run["target"], "developer_handoff")
            self._change(run, "needs_attention", "developer_handoff", verdict="unknown", manually_intervened=True)

    def guard_target(self, target, action):
        if self.is_internal():
            return
        device = self._managed_device(target)
        resources = self._resources(target, device)
        if action in {"exec.start", "job.start", "job.install", "transfer.start", "session.open", "upload"}:
            self.manager.boards.guard_write(resources)
        busy = self._conflicts(resources)
        if busy and action not in {"job.status", "job.logs", "job.list", "read", "download"}:
            raise RemoteError("test_resource_busy", "A test owns this device; inspect or resolve it before another operation", {"runs": busy})
        if not device or not device.get("enabled", True):
            return
        if action == "session.open.developer":
            return
        if action in {"exec", "exec.start", "session", "session.open", "job", "job.start", "job.install", "transfer.start", "upload"}:
            raise RemoteError("test_managed_target", "Use the approved interactive test interface for this device")

    def guard_session(self, id, action, developer=False):
        if self.is_internal():
            return
        record = self.manager.store.get(id)
        device = self._managed_device(record.get("target"))
        if action in {"read", "wait", "resize", "session.read", "session.wait", "session.resize"}:
            return
        resources = self._resources(record["target"], device)
        if not developer and action not in {"close", "leave", "session.close", "session.leave"}:
            self.manager.boards.guard_write(resources)
        busy = self._conflicts(resources)
        if busy and not (developer and id in self.active and action not in {"close", "leave", "session.close", "session.leave"}):
            raise RemoteError("test_resource_busy", "An unresolved test still owns this frontend", {"runs": busy})
        if not device or not device.get("enabled", True):
            return
        if developer and action not in {"close", "leave", "session.close", "session.leave"}:
            return
        if busy:
            raise RemoteError("test_resource_busy", "An unresolved test still owns this frontend", {"runs": busy})
        if developer:
            return
        raise RemoteError("test_managed_session", "Use the test interface; developer takeover is available in the console")

    def guard_mutation(self, target, before, after):
        if before == after:
            return
        # Replacing credentials repairs future connections; it does not change
        # an already-running test's endpoint, command, parser or resource map.
        if before is not None and after is not None and _without_auth(before) == _without_auth(after):
            return
        active = self._active_run_ids(target)
        if before is not None:
            try:
                active = sorted(set(active) | set(self._conflicts(self._resources(target))))
            except RemoteError:
                pass
        if active:
            raise RemoteError("test_configuration_busy", "Pending or unresolved tests still reference this target", {"runs": active})

    def guard_config_change(self, before, after):
        if before.get("testing") == after.get("testing") and before.get("profiles") == after.get("profiles"):
            return
        active = self._active_run_ids()
        if active:
            raise RemoteError("test_configuration_busy", "Resolve or cancel pending tests before changing test definitions or profiles", {"runs": active})

    def update_blockers(self):
        runs = [id for id, in self.db.execute("""SELECT id FROM testing_runs WHERE
            json_extract(data,'$.state') IN ('queued','running') OR json_extract(data,'$.resource_held')=1 ORDER BY rowid""")]
        return [{"code": "interactive_tests", "ids": runs, "count": len(runs)}] if runs else []

    def prepare_update_shutdown(self, update_id):
        """Freeze scheduling before the updater cancels or closes frontends."""
        self.closed = True
        self.shutdown_update_id = update_id
        records = [json.loads(raw) for raw, in self.db.execute("""SELECT data FROM testing_runs
            WHERE json_extract(data,'$.state') IN ('queued','running','needs_attention')""").fetchall()]
        results = []
        for run in records:
            run["update_id"] = update_id
            self._pause(run["target"], "update_shutdown")
            if run["state"] == "queued" and not self._may_have_sent(run):
                self._change(run, "cancelled", "update_shutdown", verdict="not_evaluated", finished_at=time.time())
            else:
                self._save(run)
            results.append({"id": run["id"], "state": run["state"]})
        return results

    async def cancel_for_update(self, id, update_id, timeout):
        """Send a configured cancellation once, retaining uncertain outcomes."""
        run = self._get(id)
        if run["state"] in _FINISHED:
            return {"id": id, "state": run["state"], "outcome": "already_finished"}
        session = self.manager.sessions.get(run.get("session_id"))
        command = run["definition"].get("cancel_command")
        parser = self.parsers.get(id)
        try:
            async with asyncio.timeout(timeout):
                if session and command and parser and self.active.get(session.id) == id:
                    if not run.get("cancel_request"):
                        text = render_command(command, run["parameters"], id, run.get("remote_id"))
                        run.update(cancel_request=f"update-{update_id}-{id}", cancel_requested_at=time.time())
                        self._save(run)
                        self._event(run, "cancel_requested", reason="update_shutdown")
                        parser.cancel_requested = True
                        async with session.lock:
                            with self.internal():
                                await self.manager._session_send(session, text, True, False)
                    while self._get(id)["state"] not in _FINISHED:
                        if parser.result is not None:
                            await self._settle(self._get(id), session)
                            break
                        self.events[id].clear()
                        await self.events[id].wait()
        except Exception:
            # The request may have reached the device. Preserve its ID and
            # close the connection without replaying cancellation or business input.
            pass
        current = self._get(id)
        if current["state"] not in _FINISHED:
            self._change(current, "needs_attention", "update_shutdown", verdict="unknown", update_id=update_id)
        return {"id": id, "state": current["state"], "outcome":
                "confirmed" if current["state"] in _FINISHED else "unknown"}

    def target_runtime_blockers(self, target):
        live = {id for group in (self.workers, self.reconciling) for id, work in group.items() if not work.done()}
        return sorted(id for id, in self.db.execute("""SELECT id FROM testing_runs WHERE target=?
            AND id IN (SELECT value FROM json_each(?))""", (target, json.dumps(sorted(live)))))

    def target_ownership(self, target, conflicts):
        active = "json_extract(data,'$.state') IN ('queued','running','needs_attention') OR json_extract(data,'$.resource_held') IS 1"
        completed = self.db.execute(f"SELECT count(*) FROM testing_runs WHERE target=? AND NOT ({active})", (target,)).fetchone()[0]
        held = self.db.execute(f"""SELECT id,json_extract(data,'$.state') FROM testing_runs
            WHERE (target=? OR id IN (SELECT value FROM json_each(?))) AND ({active}) ORDER BY rowid""",
            (target, json.dumps(sorted(conflicts))))
        return completed, list(held)

    def release_target_runtime(self, target, generation):
        """Drop inactive runtime caches; retain results, archives and dedup IDs."""
        if self.target_runtime_blockers(target) or self._active_run_ids(target, generation):
            raise RemoteError("test_configuration_busy", "Testing still owns runtime resources for this device")
        rows = self.db.execute("""SELECT id,json_extract(data,'$.session_id') FROM testing_runs WHERE target=?
            AND json_extract(data,'$.target_generation')=?""", (target, generation))
        ids = set()
        sessions = {id for name, id in self.sessions.items() if name == target}
        for id, sid in rows:
            ids.add(id)
            if sid:
                sessions.add(sid)
        shared_sessions = {id for name, id in self.sessions.items() if name != target}
        count = 0
        for mapping in (self.parsers, self.normalizers, self.archives, self.events):
            for id in ids:
                count += mapping.pop(id, None) is not None
        self.raw_sources.difference_update(ids)
        for id in sessions - shared_sessions:
            self.session_bindings.pop(id, None)
            self.retired_sessions.discard(id)
            self.active.pop(id, None)
        removed_session = self.sessions.pop(target, None) is not None
        controls = self.db.execute("DELETE FROM testing_controls WHERE target=?", (target,)).rowcount
        self.db.commit()
        return {"testing_sessions": int(removed_session), "testing_controls": controls, "testing_caches": count}

    def pause(self, target):
        if target not in self._document().get("devices", {}):
            raise RemoteError("test_not_configured", "Unknown testing device")
        self._pause(target, "explicit_pause")
        return {"target": target, **self._control(target)}

    def resume(self, target):
        if target not in self._document().get("devices", {}):
            raise RemoteError("test_not_configured", "Unknown testing device")
        id = self.sessions.get(target)
        if id in self.manager.sessions and self.manager.sessions[id].developer_hold:
            raise RemoteError("developer_control", "Return terminal control in the console before resuming tests")
        if id in self.manager.sessions and id in self.retired_sessions:
            raise RemoteError("test_reconnect_required", "Close the resolved unknown frontend explicitly before resuming", {"session_id": id})
        conflicts = self._conflicts(self._resources(target))
        if any(self._get(id)["state"] == "needs_attention" for id in conflicts):
            raise RemoteError("test_resource_busy", "Resolve the unknown test before resuming its queue", {"runs": conflicts})
        self.db.execute("INSERT OR REPLACE INTO testing_controls VALUES (?,?)", (target, json.dumps({"paused": False, "reason": None})))
        self.db.commit()
        self._kick()
        return {"target": target, **self._control(target)}

    async def cancel(self, id, request_id, expected_state=None):
        run = self._get(id, expected_state)
        if not isinstance(request_id, str) or not 1 <= len(request_id) <= 200:
            raise RemoteError("invalid_request_id", "A stable cancellation request ID is required")
        if run["state"] == "queued":
            self._change(run, "cancelled", "cancelled_before_send", verdict="not_evaluated", finished_at=time.time())
            self._kick()
            return self._public(run)
        if run["state"] in {"completed", "cancelled", "rejected"}:
            return self._public(run)
        if run.get("cancel_request"):
            if run["cancel_request"] != request_id:
                raise RemoteError("test_cancel_pending", "A cancel request was already sent; inspect its acknowledgement")
            return self._public(run)
        definition = run["definition"]
        if not definition.get("cancel_command"):
            raise RemoteError("test_cancel_unsupported", "No verified device cancellation command is configured; inspect or take over manually")
        session = self.manager.sessions.get(run.get("session_id"))
        if session is None or session.developer_hold:
            raise RemoteError("test_cancel_unavailable", "Cancellation needs the original live frontend under automatic control")
        command = render_command(definition["cancel_command"], run["parameters"], id, run.get("remote_id"))
        run.update(cancel_request=request_id, cancel_requested_at=time.time())
        self._save(run)
        self.parsers[id].cancel_requested = True
        self._event(run, "cancel_requested")
        try:
            with self.internal():
                await self.manager.session_write(session.id, command, session.token, newline=True)
        except Exception:
            current = self._get(id)
            if current["state"] not in _FINISHED:
                self._change(current, "needs_attention", "test_cancel_uncertain", verdict="unknown")
            raise
        return self.get(id)

    async def reconcile(self, id, expected_state=None):
        if expected_state is not None:
            self._get(id, expected_state)
        task = self.reconciling.get(id)
        if task is None or task.done():
            task = self.manager.launch(self._reconcile(id, expected_state))
            self.reconciling[id] = task
            task.add_done_callback(lambda complete: self.reconciling.pop(id, None))
        return await asyncio.shield(task)

    async def _reconcile(self, id, expected_state=None):
        run = self._get(id, expected_state)
        if run["state"] in {"completed", "cancelled", "rejected"}:
            return self._public(run)
        if run["state"] == "queued":
            raise RemoteError("test_not_started", "This test has not been dispatched")
        definition = run["definition"]
        if not definition.get("query_command"):
            raise RemoteError("test_reconcile_unsupported", "This definition has no verified read-only status query")
        if run.get("manually_intervened") or run.get("log_incomplete"):
            raise RemoteError("test_manual_resolution_required", "Intervened or incomplete evidence needs explicit developer resolution")
        session = await self._session(run, reconnect=run.get("session_id") not in self.manager.sessions)
        run = self._get(id, expected_state)
        if run["state"] in _FINISHED:
            return self._public(run)
        self._bind(run, session, restore=True)
        command = render_command(definition["query_command"], run["parameters"], id, run.get("remote_id"))
        self._event(run, "read_only_reconcile")
        with self.internal():
            await self.manager.session_write(session.id, command, session.token, newline=True)
        return self.get(id)

    def resolve(self, id, note, confirm=False, expected_state=None):
        if confirm is not True or not isinstance(note, str) or not note.strip() or len(note) > 2000:
            raise RemoteError("test_resolution_required", "Explicit confirmation and a short reason are required to release device ownership")
        run = self._get(id, expected_state)
        if run["state"] == "queued":
            raise RemoteError("test_not_started", "Cancel an unsent queued test instead")
        if run["state"] == "running":
            raise RemoteError("test_still_running", "Pause or take over the run and verify device state before resolving it")
        if run["state"] != "needs_attention":
            return self._public(run)
        from .redact import Redactor, target_secrets
        note = Redactor(target_secrets(self.manager.config.target(run["target"]))).clean(note)
        run.update(resolved_at=time.time(), resolution_note=note, phase="resolved", finished_at=time.time())
        self._change(run, "completed", "manually_released", verdict="unknown", pause_reason="resolution_requires_resume")
        session_id = run.get("session_id")
        if session_id and self.active.get(session_id) == id:
            self.active.pop(session_id)
            self.retired_sessions.add(session_id)
        # Keep a live frontend discoverable so the developer can inspect/close it;
        # explicit resume is still required and never repeats the old command.
        return self._public(run)

    def logs(self, id, stream="normalized", offset=0, limit=65536):
        run = self._get(id)
        if run.get("archive_cleaned"):
            raise RemoteError("test_evidence_removed", "This archive was explicitly cleaned; the result and request ID are still retained",
                              {"id": id, "cleaned_at": run.get("archive_cleaned_at"), "log_incomplete": True})
        if stream == "raw":
            if REQUEST_SOURCE.get() != "developer_console":
                raise RemoteError("raw_access_denied", "Only a local developer may export original evidence. Agents receive normalized logs")
        result = self._archive(run).read(stream, offset, limit, expected_size=run.get("log_sizes", {}).get(stream))
        result.update(id=id, log_incomplete=run.get("log_incomplete", False), raw_capture=run["raw_capture"])
        return result

    def replay(self, test=None, text="", definition=None, run_id="replay"):
        if definition is None:
            definition = self._document().get("definitions", {}).get(test)
        if definition is None:
            raise RemoteError("test_not_configured", "Choose a test or provide a draft definition")
        if not isinstance(run_id, str) or not 1 <= len(run_id) <= 128:
            raise RemoteError("invalid_params", "A short replay run ID is required")
        return replay(validate_definition(definition), text, run_id)

    def report(self, id, format="json"):
        run = self._get(id)
        if format not in {"json", "junit"}:
            raise RemoteError("invalid_format", "Report format must be json or junit")
        events = [json.loads(row[0]) for row in self.db.execute("SELECT data FROM testing_events WHERE run_id=? ORDER BY seq", (id,))]
        # Parameters are flat, validated scalars. Compare key/value pairs so different
        # serialization orders in historical records remain equivalent.
        expected = json.dumps(run["parameters"])
        rows = self.db.execute("""SELECT data FROM testing_runs WHERE target=? AND id!=?
            AND json_extract(data,'$.test')=? AND json_extract(data,'$.definition_version')=?
            AND json_extract(data,'$.state')='completed'
            AND NOT EXISTS (SELECT key,atom FROM json_each(data,'$.parameters') EXCEPT SELECT key,atom FROM json_each(?))
            AND NOT EXISTS (SELECT key,atom FROM json_each(?) EXCEPT SELECT key,atom FROM json_each(data,'$.parameters'))
            ORDER BY rowid DESC LIMIT 20""", (run["target"], id, run["test"], run["definition_version"], expected, expected))
        comparable = [json.loads(raw) for raw, in rows][::-1]
        report = {"run": self._public(run), "events": events, "evidence": run["evidence"], "metrics": run["metrics"],
                  "comparison": [{"id": item["id"], "verdict": item["verdict"], "metrics": item["metrics"], "created_at": item["created_at"]}
                                 for item in comparable],
                  "archive": run.get("archive_manifest", []) if run.get("archive_cleaned") else self._archive(run).manifest(),
                  "guarantee": "Local evidence only; no guarantee of remote survival or missing-output recovery after disconnect"}
        base = {"id": id, "state": run["state"], "verdict": run["verdict"], "format": format}
        if format == "json":
            return {**base, "report": report}
        root = ET.Element("testsuite", name="remote-mng", tests="1", failures="1" if run["verdict"] == "fail" else "0",
                          errors="1" if run["verdict"] not in {"pass", "fail"} else "0")
        case = ET.SubElement(root, "testcase", name=run["test"], classname=run["target"],
                             time=str(max(0, run.get("finished_at", time.time()) - run.get("started_at", run["created_at"]))))
        if run["verdict"] == "fail":
            ET.SubElement(case, "failure", message="Device reported a verified failed test")
        elif run["verdict"] != "pass":
            ET.SubElement(case, "error", message=run.get("reason") or "Test has no confirmed result")
        ET.SubElement(case, "system-out").text = json.dumps({"id": id, "evidence": run["evidence"], "log_incomplete": run["log_incomplete"]})
        return {**base, "content": ET.tostring(root, encoding="unicode")}

    def cleanup(self, id, dry_run=True, expected_plan=None, expected_state=None):
        if type(dry_run) is not bool:
            raise RemoteError("invalid_params", "dry_run must be a boolean")
        run = self._get(id, expected_state)
        if run["state"] not in {"completed", "cancelled", "rejected"} or run.get("resource_held"):
            raise RemoteError("test_cleanup_active", "Export and resolve the test before cleaning its evidence")
        archive = self._archive(run)
        # All names are generated by this module; never follow caller paths or symlinks.
        root = self.root.resolve()
        if archive.path.is_symlink() or archive.path.resolve().parent != root:
            raise RemoteError("test_cleanup_path", "Archive path is not a private test directory")
        children = list(archive.path.iterdir())
        if any(item.is_symlink() or not item.is_file() or not regex.fullmatch(r"(?:raw|normalized|events)\.\d{8}\.bin", item.name)
               for item in children):
            raise RemoteError("test_cleanup_path", "The archive contains unexpected files; no files were removed")
        manifest = archive.manifest()
        plan = fingerprint([id, run["state"], run.get("resource_held"), manifest])
        value = {"id": id, "dry_run": dry_run, "plan": plan, "expected_plan": plan,
                 "files": manifest, "bytes": sum(item["size"] for item in manifest),
                 "retained": ["request_id", "test_result", "evidence_hashes", "audit_events"]}
        if dry_run:
            return value
        if not expected_plan or expected_plan != plan:
            raise RemoteError("test_cleanup_conflict", "Preview the current archive and apply its exact cleanup plan")
        if run.get("archive_cleaned"):
            return {**value, "cleaned": True}
        # Commit the tombstone before deleting. A crash cannot present partial evidence as complete.
        run.update(archive_cleaned=True, archive_cleaned_at=time.time(), archive_manifest=manifest)
        self._save(run)
        self.db.execute("INSERT INTO testing_events(run_id,data) VALUES (?,?)",
                        (id, json.dumps({"event": "archive_cleaned", "time": time.time(), "bytes": value["bytes"], "plan": plan})))
        self.db.commit()
        for child in children:
            child.unlink()
        return {**value, "cleaned": True}

    async def close(self):
        self.closed = True
        for raw, in self.db.execute("SELECT data FROM testing_runs WHERE json_extract(data,'$.state')='running'").fetchall():
            reason = "update_shutdown" if getattr(self, "shutdown_update_id", None) else "local_manager_stopped"
            self._change(json.loads(raw), "needs_attention", reason, verdict="unknown")
        tasks = list(self.workers.values()) + list(self.reconciling.values()) + ([self.scheduler] if self.scheduler and not self.scheduler.done() else [])
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

"""Measure a local overview with a full page of tasks and unrelated durable history."""
import json
import sqlite3

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from remote_mng.core import Manager, Session
from remote_mng.dashboard import install_dashboard
from remote_mng.redact import Redactor
from remote_mng.store import Store


def insert_records(db, records):
    db.executemany("INSERT INTO records VALUES (?,?,?)",
                   ((record["id"], record["kind"], json.dumps(record)) for record in records))


def add_history(manager, start, stop):
    with manager.store.db as db:
        insert_records(db, ({"id": f"other-{i}", "kind": "job_reference", "job_id": f"unlinked-{i}",
                             "target": "lab", "target_generation": "old", "state": "succeeded"}
                            for i in range(start, stop)))


def job_record(id, i, state, observed, generation, **extra):
    return {"id": id, "kind": "job_reference", "target": "lab", "target_generation": generation,
            "job_id": f"job-{i}", "observed_at": observed, "state": state,
            "result": {"evidence": id}, **extra}


def prepare_page(manager):
    manager.config.put("lab", {"host": "127.0.0.1"})
    generation = manager.lifecycle.current("lab")
    with manager.store.db as db:
        for i in range(105):
            task = {"id": f"task-{i}", "target": "lab", "target_generation": generation, "sealed": True,
                    "title": f"Deployment {i}", "created_at": 1, "updated_at": 1}
            job = {"kind": "job", "target": "lab", "job_id": f"job-{i}"}
            step = {"id": "start", "state": "running", "method": "job.start", "resource": job}
            db.execute("INSERT INTO taskbook_tasks VALUES (?,?)", (task["id"], json.dumps(task)))
            db.execute("INSERT INTO taskbook_steps VALUES (?,?,?)", (task["id"], step["id"], json.dumps(step)))
        insert_records(db, (job_record(f"ref-{i}", i, "succeeded", 5, generation) for i in range(105)))
        insert_records(db, [
            job_record("newest-valid", 104, "unknown", 8, generation),
            job_record("stale-later-row", 104, "running", 6, generation),
            job_record("foreign-generation", 104, "succeeded", 10, "old"),
            job_record("different-intent", 104, "failed", 12, generation, error={"code": "job_id_conflict"}),
        ])
        insert_records(db, ({"id": f"s-{i}", "kind": "session", "state": "open" if i % 2 else "closed",
                             "target": "lab", "profile": {}} for i in range(120)))
        insert_records(db, ({"id": f"audit-{i}", "kind": "console_audit"} for i in range(110)))


def read_cost(db, read):
    statements = []
    ticks = 0

    def tick():
        nonlocal ticks
        ticks += 1
        return 0

    db.set_trace_callback(statements.append)
    db.set_progress_handler(tick, 100)
    try:
        value = read()
    finally:
        db.set_trace_callback(None)
        db.set_progress_handler(None, 0)
    return value, statements, ticks


async def test_overview_with_history_queries_only_this_page(tmp_path):
    manager = Manager(tmp_path)
    token = "local-overview-fixture-token-" + "x" * 32
    app = web.Application()
    install_dashboard(app, manager, token, lambda: {"running": True})
    try:
        prepare_page(manager)
        add_history(manager, 0, 1000)
        async with TestClient(TestServer(app, host="127.0.0.1")) as client:
            r = await client.get("/ui/api/overview", headers={"Authorization": "Bearer " + token})
            assert r.status == 200, await r.text()
            result = (await r.json())["result"]
        assert [t["id"] for t in result["tasks"]] == [f"task-{i}" for i in range(104, 4, -1)]
        assert result["tasks"][0]["state"] == "needs_attention"
        assert result["tasks"][1]["state"] == "succeeded"
        assert result["tasks"][0]["step_count"] == 1 and "steps" not in result["tasks"][0]
        assert result["counts"] == {"tasks_returned": 100, "operations_total": 1109,
                                    "sessions_total": 120, "active_sessions": 60,
                                    "active_tasks": 0, "attention_tasks": 1, "attention": 1}
        assert result["truncated"] == {"sessions": True, "operations": True}
        assert [op["id"] for op in result["operations"]] == [f"other-{i}" for i in range(999, 899, -1)]
        assert [s["id"] for s in result["sessions"]] == [f"s-{i}" for i in range(119, 19, -1)]
        assert [a["id"] for a in result["audit"]] == [f"audit-{i}" for i in range(109, 9, -1)]
        detail = await manager.taskbook.get("task-104")
        assert detail["steps"][0]["result"]["evidence"] == "newest-valid"
        assert not manager.sessions and not manager.tasks

        db = manager.store.db
        # Compare the same warm page before/after growing unrelated history.
        # VM instruction counts catch full scans even if the SQL statement count is unchanged.
        def query_page():
            return manager.taskbook.summaries(100)

        _, single, _ = read_cost(db, lambda: manager.taskbook.summaries(1))
        page, full, cost = read_cost(db, query_page)
        add_history(manager, 1000, 6000)
        later, additional, later_cost = read_cost(db, query_page)
        assert page == later
        assert len(single) == len(full) == len(additional) <= 5
        assert later_cost <= cost + 5
        jobs = next(sql for sql in full if "r.kind='job_reference'" in sql)
        plan = list(db.execute("EXPLAIN QUERY PLAN " + jobs))
        assert any("SEARCH r USING INDEX records_job_binding" in row[3] for row in plan)

        # After new observations arrive, committing one updated task and a full
        # page of updated tasks should also take the same number of statements.
        with db:
            db.execute("""UPDATE records SET data=json_set(data,'$.observed_at',20)
                          WHERE id GLOB 'ref-*'""")
        _, dirty_one, _ = read_cost(db, lambda: manager.taskbook.summaries(1))
        _, dirty_page, _ = read_cost(db, query_page)
        assert len(dirty_one) == len(dirty_page) == len(full) + 4
    finally:
        await manager.close()


async def test_workspace_overview_skips_legacy_queries_and_keeps_pending(tmp_path, monkeypatch):
    manager = Manager(tmp_path)
    token = "local-overview-fixture-token-" + "x" * 32
    headers = {"Authorization": "Bearer " + token}
    app = web.Application()
    install_dashboard(app, manager, token, lambda: {"running": True, "version": "fixture"})
    prepare_page(manager)
    decisions = [{"workflow_run_id": "flow-1", "state": "needs_attention", "decision": {"step_id": "confirm"}}]
    monkeypatch.setattr(manager.workflows, "pending_decisions", lambda: (decisions, 2))

    def unexpected_query(*args, **kwargs):
        raise AssertionError("Workspace polling should not fetch legacy history")

    try:
        async with TestClient(TestServer(app, host="127.0.0.1")) as client:
            full = await client.get("/ui/api/overview", headers=headers)
            assert full.status == 200, await full.text()
            original = (await full.json())["result"]

            for obj, attr in (
                (manager.taskbook, "summaries"), (manager.taskbook, "dashboard_groups"),
                (manager.store, "operation_records"), (manager, "session_summaries"),
                (manager.store, "activity_counts"), (manager.store, "size"),
            ):
                monkeypatch.setattr(obj, attr, unexpected_query)
            store_list = manager.store.list

            def list_without_audit(kind, *args, **kwargs):
                assert kind != "console_audit"
                return store_list(kind, *args, **kwargs)

            monkeypatch.setattr(manager.store, "list", list_without_audit)
            manager.maintenance = True
            path = "/ui/api/overview?scope=workspace"
            assert (await client.get(path)).status == 401
            assert (await client.get(path, headers={**headers, "Origin": "https://example.com"})).status == 403
            assert (await client.get("/ui/api/overview?scope=unknown", headers=headers)).status == 400

            session_id = "live-fixture"
            manager.store.put({"id": session_id, "kind": "session", "state": "open", "controller": "developer:tab"})
            session = Session(session_id, None, Redactor([]), {})
            session.controller = "developer:tab"
            session.control_expires_at = 1
            manager.sessions[session_id] = session

            response = await client.get(path, headers=headers)
            assert response.status == 200, await response.text()
            result = (await response.json())["result"]
            assert result == {key: original[key] for key in ("server", "targets", "attention")} | {
                "counts": {"attention": original["counts"]["attention"]},
            }
            assert result["targets"][0]["name"] == "lab"
            assert result["attention"] == decisions + [original["attention"][1]]
            assert result["attention"][1]["task_id"] == "task-104"
            assert result["counts"] == {"attention": 3}
            assert len(await response.read()) < len(await full.read()) / 2
            assert manager.store.get(session_id)["control_state"] == "developer_hold"
    finally:
        manager.sessions.clear()
        await manager.close()


async def test_latest_checks_seek_by_current_binding_and_kind(tmp_path):
    manager = Manager(tmp_path)
    try:
        manager.config.put("lab", {"host": "127.0.0.1"})
        binding = manager.target_check_binding("lab")
        keys = [("lab", binding["target_generation"], binding["target_config_fingerprint"])]
        db = manager.store.db

        def insert_checks(start, stop):
            with db:
                insert_records(db, ({"id": f"checked-{i}", "target": "lab", **binding,
                                     "kind": "target_inspection" if i % 2 else "storage_health"}
                                    for i in range(start, stop)))

        def checks():
            return manager.store.latest_target_checks(keys)

        insert_checks(0, 100)
        _, _, cost = read_cost(db, checks)
        insert_checks(100, 5000)
        with db:
            insert_records(db, [{"id": "foreign", "target": "lab", **binding, "target_generation": "other",
                                 "kind": "storage_health"},
                                {"id": "stale", "target": "lab", **binding, "target_config_fingerprint": "old",
                                 "kind": "target_inspection"}])
        found, statements, later_cost = read_cost(db, checks)
        assert found[("lab", "target_inspection")]["id"] == "checked-4999"
        assert found[("lab", "storage_health")]["id"] == "checked-4998"
        assert len(statements) == 1 and later_cost <= cost + 3
    finally:
        await manager.close()


async def test_session_summary_expires_visible_and_older_leases(tmp_path, monkeypatch):
    manager = Manager(tmp_path)
    try:
        for id in ("older", "offline", "newer"):
            manager.store.put({"id": id, "kind": "session", "state": "open", "controller": "developer:tab"})
            if id != "offline":
                session = Session(id, None, Redactor(["secret-text"]), {"label": "secret-text"})
                session.controller = "developer:tab"
                session.control_expires_at = 1
                manager.sessions[id] = session
        def no_log_read(*args):
            raise AssertionError("Overview must not open a terminal log")
        monkeypatch.setattr(manager.store, "size", no_log_read)
        recent, offline = manager.session_summaries(2)
        assert recent["id"] == "newer" and recent["control_state"] == "developer_hold"
        assert "secret-text" not in json.dumps(recent["profile"])
        assert offline["id"] == "offline" and offline["control_state"] == "unavailable"
        assert manager.store.get("older")["control_state"] == "developer_hold"
        assert manager.store.activity_counts()["active_sessions"] == 3
    finally:
        manager.sessions.clear()
        await manager.close()


def test_overview_indexes_accept_legacy_rows_and_previous_writes(tmp_path):
    path = tmp_path / "state.sqlite3"
    with sqlite3.connect(path) as previous:
        previous.execute("CREATE TABLE records (id TEXT PRIMARY KEY, kind TEXT, data TEXT)")
        insert_records(previous, [{"id": "legacy", "kind": "job_reference", "job_id": "one",
                                   "target": "lab", "state": "succeeded"}])
    previous.close()
    store = Store(tmp_path)
    assert store.operation_records(10)[0]["id"] == "legacy"
    store.close()
    # A previous release uses the same three columns and can read and append after upgrade.
    previous = sqlite3.connect(path)
    try:
        assert previous.execute("SELECT kind FROM records WHERE id='legacy'").fetchone() == ("job_reference",)
        with previous:
            insert_records(previous, [{"id": "rolled-back", "kind": "exec", "state": "succeeded"}])
    finally:
        previous.close()

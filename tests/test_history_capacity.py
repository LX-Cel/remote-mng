"""Bound materialized rows, queries and SQLite work independently of archived history."""
from contextlib import contextmanager
import json
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from remote_mng.console_files import ConsoleFiles
from remote_mng.core import Manager


@contextmanager
def measured(db):
    selects = []
    ticks = []
    db.set_trace_callback(lambda sql: selects.append(sql) if sql.lstrip().upper().startswith("SELECT") else None)
    db.set_progress_handler(lambda: ticks.append(1) or 0, 1000)
    try:
        with patch("json.loads", wraps=json.loads) as decoded:
            yield selects, ticks, decoded
    finally:
        db.set_progress_handler(None, 0)
        db.set_trace_callback(None)


def samples(n):
    for i in range(n):
        key = f"{i:05d}"
        run = {"id": "test-" + key, "target": "lab", "test": "smoke", "state": "completed",
               "created_at": 1700000000, "target_generation": "gen", "target_snapshot_format": 2,
               "definition_version": "v1", "parameters": {"x": 42}, "verdict": "pass",
               "metrics": {}, "evidence": [], "archive_cleaned": True}
        yield key, run


async def test_ten_thousand_archived_rows_are_paged_at_source_and_startup_is_incremental(tmp_path, record_testsuite_property):
    mgr = Manager(tmp_path)
    try:
        mgr.config.put("lab", {"host": "127.0.0.1"})
        generation = mgr.lifecycle.current("lab")
        db = mgr.store.db
        with db:
            for key, run in samples(10_000):
                run["target_generation"] = generation
                data = {"target": "lab", "created_at": run["created_at"], "state": "succeeded", "target_generation": generation}
                records = [{**mgr.testing._operation_record(run), "status": "completed"},
                           {"id": "file-" + key, "kind": "transfer", "remote_path": "/tmp/" + key, "direction": "upload", **data},
                           {"id": "owner-" + key, "kind": "console_file_request", "operation_id": "file-" + key,
                            "request_id": "request-" + key, **data},
                           {"id": "job-" + key, "kind": "job_reference", "job_id": "remote-" + key, **data}]
                db.executemany("INSERT INTO records VALUES (?,?,?)",
                               ((r["id"], r["kind"], json.dumps(r)) for r in records))
                db.execute("INSERT INTO testing_runs VALUES (?,?,?,?,?)",
                           (run["id"], "lab", "request-" + key, key, json.dumps(run)))
            # A clean start after a legacy import must not reread these archives.
            # Retain one dirty ID below to prove that a missing projection is repaired.
            db.execute("DELETE FROM testing_history_dirty")
            db.execute("DELETE FROM records WHERE id='test-00000'")
            # Inject legacy unbound history and a persisted operation awaiting restart reconciliation.
            db.execute("DELETE FROM state_migrations WHERE name='target_bindings_v1'")
            for row in ({"id": "legacy", "kind": "transfer", "state": "succeeded", "target": "removed-lab", "created_at": 1},
                        {"id": "interrupted", "kind": "exec", "state": "running"}):
                db.execute("INSERT INTO records VALUES (?,?,?)", (row["id"], row["kind"], json.dumps(row)))
        files = ConsoleFiles(mgr)
        with measured(db) as (queries, ticks, decoded):
            page = files.history(limit=10)
            assert len(page["transfers"]) == 10 and page["truncated"]
            record_testsuite_property("files", f"{len(queries)} selects, {decoded.call_count} JSON loads, {len(ticks)}k VM instructions")
            assert len(queries) == 1 and decoded.call_count <= 25
            assert len(ticks) < 15, "recent transfers sorted or scanned the entire archive"
        second = files.history(limit=10, cursor=page["next_cursor"])
        assert {r["id"] for r in page["transfers"]}.isdisjoint(r["id"] for r in second["transfers"])
        assert files.history(query="request-00001", state="succeeded")["transfers"][0]["id"] == "file-00001"
        mgr.lifecycle.names.rename("lab", {"expected_target_generation": generation, "display_name": "测试板 A"})
        with measured(db) as (queries, ticks, decoded):
            page = mgr.testing.list(limit=10)
            assert {run["target_display_name"] for run in page["runs"]} == {"测试板 A"}
            assert page["runs"][0]["id"] == "test-09999" and page["next_cursor"]
            record_testsuite_property("tests", f"{len(queries)} selects, {decoded.call_count} JSON loads, {len(ticks)}k VM instructions")
            assert len(queries) == 3 and decoded.call_count <= 12 and len(ticks) < 4
        assert mgr.testing.list(limit=10, cursor=page["next_cursor"])["runs"][0]["id"] == "test-09989"
        assert mgr.testing.list(query="request-00001", state="completed")["runs"][0]["id"] == "test-00001"
        with measured(db) as (queries, ticks, decoded):
            report = mgr.testing.report("test-09999")["report"]
            assert [x["id"] for x in report["comparison"]] == [f"test-{i:05d}" for i in range(9979, 9999)]
            record_testsuite_property("report", f"{len(queries)} selects, {decoded.call_count} JSON loads, {len(ticks)}k VM instructions")
            assert len(queries) <= 4 and decoded.call_count <= 23 and len(ticks) < 8
        with measured(db) as (queries, ticks, decoded):
            assert [r["id"] for r in mgr.store.job_references("lab", "remote-00001", generation)] == ["job-00001"]
            record_testsuite_property("job", f"{len(queries)} selects, {decoded.call_count} JSON loads, {len(ticks)}k VM instructions")
            assert len(queries) == decoded.call_count == 1 and len(ticks) < 2
        with patch.object(mgr, "jobs", return_value=SimpleNamespace(status=AsyncMock(return_value={"state": "succeeded"}))):
            with measured(db) as (queries, ticks, decoded):
                result = await mgr.dispatch("job.status", {"target": "lab", "job_id": "remote-00001"})
                assert result["state"] == "succeeded"
                record_testsuite_property("job_status", f"{len(queries)} selects, {decoded.call_count} JSON loads")
                assert len(queries) < 12 and decoded.call_count < 10 and len(ticks) < 5
    finally:
        await mgr.close()

    for startup in (1, 2):
        statements = []
        connect = sqlite3.connect

        def traced_connect(*args, **kwargs):
            db = connect(*args, **kwargs)
            db.set_trace_callback(statements.append)
            return db

        start = time.perf_counter()
        with patch("sqlite3.connect", traced_connect), patch("json.loads", wraps=json.loads) as decoded:
            restarted = Manager(tmp_path)
        seconds = time.perf_counter() - start
        try:
            selects = sum(sql.lstrip().upper().startswith("SELECT") for sql in statements)
            migrated = sum(sql.startswith("INSERT INTO state_migrations") for sql in statements)
            record_testsuite_property(f"startup_{startup}", f"{selects} selects, {decoded.call_count} JSON loads, {seconds:.3f}s")
            assert migrated == (startup == 1) and decoded.call_count < 50
            assert restarted.store.get("legacy")["target_generation"].startswith("legacy-missing-")
            assert restarted.store.get("interrupted")["state"] == "unknown"
            assert restarted.store.get("test-00000")["verdict"] == "pass"
            assert restarted.store.db.execute("SELECT count(*) FROM testing_history_dirty").fetchone()[0] == 0
        finally:
            await restarted.close()

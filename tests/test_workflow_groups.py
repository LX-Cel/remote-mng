"""Local workflow grouping survives retries and leaves executable records intact."""

from contextlib import closing
import json
import sqlite3
from types import SimpleNamespace
from uuid import UUID

import pytest

from remote_mng import workflow_library
from remote_mng.core import Manager
from remote_mng.errors import RemoteError
from test_workflow_runner import DEVICE, definition, step, wait_run
from test_workflow_runner import manager  # noqa: F401


def test_updates_in_one_clock_tick_keep_commit_order_across_pages(tmp_path, monkeypatch):
    # Some Windows clocks can report the same instant for several transactions.
    ids = iter([UUID(int=1), UUID(int=2)])
    monkeypatch.setattr(workflow_library, "time", SimpleNamespace(time=lambda: 1_800_000_000.0))
    monkeypatch.setattr(workflow_library, "uuid", SimpleNamespace(uuid4=lambda: next(ids)))
    library = workflow_library.WorkflowLibrary(tmp_path)
    other = workflow_library.WorkflowLibrary(tmp_path)
    doc = definition(step("note", "report", "done"), roles=[DEVICE])

    def assert_order(*expected):
        for summary in (False, True):
            pages = [other.list(offset=i, limit=1, summary=summary, query="task") for i in range(2)]
            assert [page["workflows"][0]["id"] for page in pages] == list(expected)

    first = library.save({**doc, "name": "Task A"})["id"]
    second = other.save({**doc, "name": "Task B"})["id"]
    assert_order(second, first)
    library.save({**doc, "name": "Task A2"}, first, 1)
    assert_order(first, second)
    other.bind(second, {"board": "lab"}, 1, request_id="bind")
    assert_order(second, first)
    library.save({**doc, "name": "Task A3"}, first, 2)
    assert other.bind(second, {"board": "lab"}, 1, request_id="bind")["duplicate"]
    assert other.bind(second, {"board": "lab"}, 2)["revision"] == 2
    assert_order(first, second)


async def test_workflow_group_lifecycle_and_search(manager):  # noqa: F811
    query = manager.dispatch
    first = await query("workflow.save", {"definition": {**definition(step("note", "report", "done")), "name": "Build"}})
    second = await query("workflow.save", {"definition": {**definition(step("note", "report", "done")), "name": "Test"}})
    assert await query("workflow.groups") == {"revision": 0, "groups": []}
    assert first["group_id"] is second["group_id"] is None

    create = {"name": " CAFE\u0301 Lab ", "workflow_id": first["id"], "expected_revision": 0, "request_id": "create"}
    created = await query("workflow.group-create", create)
    group_id = created["group_id"]
    assert created == {"revision": 1, "group_id": group_id,
                       "groups": [{"id": group_id, "name": "CAFÉ Lab", "count": 1}]}
    with pytest.raises(RemoteError) as duplicate_name:
        await query("workflow.group-create", {"name": "café lab", "expected_revision": 1, "request_id": "duplicate"})
    assert duplicate_name.value.code == "group_name_exists"

    move = {"workflow_id": second["id"], "group_id": group_id, "expected_revision": 1, "request_id": "move"}
    with pytest.raises(RemoteError) as stale:
        await query("workflow.group-move", {**move, "expected_revision": 0})
    assert stale.value.code == "group_conflict" and stale.value.details == {"revision": 1}
    moved = await query("workflow.group-move", move)
    assert moved["revision"] == 2 and moved["groups"][0]["count"] == 2
    assert (await query("workflow.group-create", create))["group_id"] == group_id
    with pytest.raises(RemoteError) as reused:
        await query("workflow.group-move", {**move, "group_id": None})
    assert reused.value.code == "request_conflict"

    matches = await query("workflow.list", {"query": " café ", "limit": 1, "summary": True})
    assert matches["total"] == 2
    next_page = await query("workflow.list", {"query": " café ", "offset": 1, "limit": 1, "summary": True})
    rows = matches["workflows"] + next_page["workflows"]
    assert {row["id"] for row in rows} == {first["id"], second["id"]}
    assert all(row["group_id"] == group_id and row["group_name"] == "CAFÉ Lab" for row in rows)

    regrouped = await query("workflow.group-rename", {"group_id": group_id, "name": "部署",
                                                      "expected_revision": 2, "request_id": "rename"})
    assert regrouped["groups"] == [{"id": group_id, "name": "部署", "count": 2}]
    assert (await query("workflow.list", {"query": "café"}))["total"] == 0
    detach = {"workflow_id": second["id"], "group_id": None, "expected_revision": 3, "request_id": "detach"}
    assert (await query("workflow.group-move", detach))["revision"] == 4
    summary = await query("workflow.list", {"summary": True})
    assert [row["id"] for row in summary["workflows"]] == [first["id"], second["id"]]
    assert [row["id"] for row in (await query("workflow.list"))["workflows"]] == [second["id"], first["id"]]
    same = await query("workflow.group-move", {**detach, "expected_revision": 4, "request_id": "same"})
    assert same["revision"] == 4 and same["group_id"] is None

    end = await query("workflow.group-dissolve", {"group_id": group_id, "expected_revision": 4, "request_id": "end"})
    assert end == {"group_id": group_id, "revision": 5, "groups": []}
    for workflow in (first, second):
        assert await query("workflow.get", {"id": workflow["id"]}) == workflow


async def test_group_changes_keep_active_runs_and_export_portable(manager):  # noqa: F811
    call = manager.dispatch
    saved = await call("workflow.save", {"definition": definition(step("confirm", "confirm", "继续"))})
    ref = {"id": saved["id"], "revision": saved["revision"]}
    plan = await call("workflow.preflight", ref)
    run = await call("workflow.run", {**ref, "review_token": plan["review_token"], "request_id": "run"})
    await wait_run(manager.workflows.runner, run["id"], ["waiting"])

    added = await call("workflow.group-create", {"workflow_id": saved["id"], "name": "验证",
                                                 "expected_revision": 0, "request_id": "create"})
    assert (await call("workflow.preflight", ref))["review_token"] == plan["review_token"]
    assert (await call("workflow.get", {"id": saved["id"]}))["revision"] == saved["revision"]
    export = await call("workflow.export", ref)
    preview = await call("workflow.import-preview", {"content_b64": export["content_b64"]})
    assert preview["definition"] == saved["definition"]
    imported = await call("workflow.import", {"content_b64": export["content_b64"], "sha256": export["sha256"],
                                              "request_id": "import"})
    assert imported["group_id"] is imported["group_name"] is None
    await call("workflow.approve", {"run_id": run["id"], "step_id": "confirm"})
    history = await wait_run(manager.workflows.runner, run["id"])
    assert history["state"] == "succeeded" and not history["revision_changed"]

    await call("workflow.delete", {**ref, "request_id": "delete"})
    groups = await call("workflow.groups")
    assert groups == {"revision": 2, "groups": [{"id": added["group_id"], "name": "验证", "count": 0}]}
    assert (await call("workflow.status", {"run_id": run["id"]}))["workflow_deleted"]


async def test_group_upgrade_and_old_version_delete(tmp_path):
    database = tmp_path / "state.sqlite3"
    doc = definition(step("note", "report", "done"))
    workflow_id = "wf-legacy"
    with closing(sqlite3.connect(database)) as db, db:
        db.executescript("""
            CREATE TABLE workflow_library (
                id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, revision INTEGER NOT NULL,
                definition TEXT NOT NULL, bindings TEXT NOT NULL, generations TEXT NOT NULL,
                scripts TEXT NOT NULL, updated REAL NOT NULL);
        """)
        db.execute("INSERT INTO workflow_library VALUES (?,?,1,?,'{}','{}','{}',0)",
                   (workflow_id, doc["name"], json.dumps(doc)))

    instance = Manager(tmp_path)
    try:
        old = await instance.dispatch("workflow.get", {"id": workflow_id})
        assert old["definition"] == doc and old["group_id"] is None
        created = await instance.dispatch("workflow.group-create", {"name": "存量", "workflow_id": workflow_id,
                                                                    "request_id": "create", "expected_revision": 0})
    finally:
        await instance.close()

    # An older manager uses a connection with foreign keys disabled.
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("DELETE FROM workflow_library WHERE id=?", (workflow_id,))
    instance = Manager(tmp_path)
    try:
        groups = await instance.dispatch("workflow.groups")
        assert groups == {"revision": 2, "groups": [{"id": created["group_id"], "name": "存量", "count": 0}]}
    finally:
        await instance.close()

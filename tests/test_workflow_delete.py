"""Workflow removal preserves execution evidence and fences new dispatch."""

import asyncio

import pytest

from remote_mng.core import Manager
from remote_mng.errors import RemoteError
from test_workflow_runner import WORK, definition, step, wait_run
from test_workflow_runner import manager  # noqa: F401


async def test_delete_receipt_history_and_name_reuse(manager, tmp_path, monkeypatch):  # noqa: F811
    project = tmp_path / "project"
    project.mkdir()
    (project / "check.py").write_text("print('retained stdout')\nraise SystemExit(4)\n", encoding="utf-8")
    doc = definition(step("check", "local", script="check.py"), roles=[WORK], requires=["check.py"])
    save = {"definition": doc, "request_id": "save"}
    workflow = await manager.dispatch("workflow.save", save)
    flow_id = workflow["id"]
    bound = await manager.dispatch("workflow.bind", {
        "id": flow_id, "revision": workflow["revision"], "bindings": {"project": str(project)},
        "request_id": "bind",
    })
    remove = {"id": flow_id, "revision": bound["revision"], "request_id": "delete"}
    with pytest.raises(RemoteError) as stale:
        await manager.dispatch("workflow.delete", {**remove, "revision": workflow["revision"]})
    assert stale.value.code == "workflow_revision_conflict"
    assert stale.value.details == {"id": flow_id, "revision": bound["revision"]}

    launch = {**remove, "request_id": "run"}
    started = await manager.dispatch("workflow.run", launch)
    run_id = started["id"]
    runner = manager.workflows.runner
    failed = await wait_run(runner, run_id)
    assert not failed["workflow_deleted"] and failed["state"] == "failed"
    initial = failed["retryable_step"]
    operation = failed["steps"][0]["resource"]["operation_id"]

    def delete_before_running(run, **kwargs):
        # Another API request removes the workflow after retry has reviewed the old run.
        manager.workflows.library.delete(**remove)
        write_run(run, **kwargs)

    write_run = runner._save
    with monkeypatch.context() as patch:
        patch.setattr(runner, "_save", delete_before_running)
        with pytest.raises(RemoteError) as stopped_retry:
            await manager.dispatch("workflow.retry", {
                "run_id": run_id, "step_id": initial["id"], "expected_request_id": initial["request_id"],
            })
    assert stopped_retry.value.code == "workflow_not_found"
    receipt = {"id": flow_id, "revision": bound["revision"], "deleted": True}
    assert await manager.dispatch("workflow.delete", remove) == receipt
    with pytest.raises(RemoteError) as conflicting:
        await manager.dispatch("workflow.delete", {**remove, "revision": workflow["revision"]})
    assert conflicting.value.code == "request_conflict"
    with pytest.raises(RemoteError) as absent:
        await manager.dispatch("workflow.save", save)
    assert absent.value.code == "workflow_not_found"
    with pytest.raises(RemoteError) as duplicate_id:
        await manager.dispatch("workflow.save", {**save, "request_id": remove["request_id"]})
    assert duplicate_id.value.code == "request_conflict"
    assert (await manager.dispatch("workflow.list"))["total"] == 0

    new_flow = await manager.dispatch("workflow.save", {**save, "request_id": "save-again"})
    assert new_flow["id"] != flow_id and new_flow["name"] == workflow["name"]
    history = await manager.dispatch("workflow.runs", {"id": flow_id})
    assert history["total"] == 1 and history["runs"][0]["workflow_deleted"]
    retained = await manager.dispatch("workflow.status", {"run_id": run_id})
    assert retained["workflow_deleted"] and retained["current_revision"] is None
    assert retained["definition"] == doc and retained["steps"] == failed["steps"]
    assert "retryable_step" not in retained
    assert manager.store.read(operation, "stdout")["data"].strip() == "retained stdout"
    assert await manager.dispatch("workflow.run", launch) == retained
    assert await manager.dispatch("workflow.request-get", {"id": flow_id, "request_id": "run"}) == retained

    # Open a fresh manager against the same database to verify durable resolution.
    await manager.close()
    reopened = Manager(manager.config.home)
    try:
        assert await reopened.dispatch("workflow.delete", remove) == receipt
        assert (await reopened.dispatch("workflow.status", {"run_id": run_id}))["workflow_deleted"]
    finally:
        await reopened.close()


async def test_delete_redirects_to_active_run(manager, monkeypatch):  # noqa: F811
    workflow = await manager.dispatch("workflow.save", {"definition": definition(step("gate", "confirm", "核对"))})
    remove = {"id": workflow["id"], "revision": workflow["revision"], "request_id": "delete"}
    runner = manager.workflows.runner
    ready = asyncio.Event()
    drive = runner._drive

    async def pause(run_id):
        await ready.wait()
        await drive(run_id)

    monkeypatch.setattr(runner, "_drive", pause)
    run = await manager.dispatch("workflow.run", {**remove, "request_id": "run"})
    try:
        with pytest.raises(RemoteError) as running:
            await manager.dispatch("workflow.delete", remove)
        assert running.value.code == "workflow_in_use"
        assert running.value.details == {"run_id": run["id"], "state": "running"}
    finally:
        ready.set()
    await wait_run(runner, run["id"], ["waiting"])
    with pytest.raises(RemoteError) as waiting:
        await manager.dispatch("workflow.delete", remove)
    assert waiting.value.code == "workflow_in_use"
    assert waiting.value.details == {"run_id": run["id"], "state": "waiting"}
    await manager.dispatch("workflow.approve", {"run_id": run["id"], "step_id": "gate"})
    assert (await wait_run(runner, run["id"]))["state"] == "succeeded"
    assert (await manager.dispatch("workflow.delete", remove))["deleted"]


async def test_concurrent_delete_fences_already_reviewed_start(manager, monkeypatch):  # noqa: F811
    workflow = await manager.dispatch("workflow.save", {"definition": definition(step("show", "report", "started"))})
    remove = {"id": workflow["id"], "revision": workflow["revision"], "request_id": "delete"}
    runner = manager.workflows.runner
    start = runner.start
    reviewed = asyncio.Event()
    deleted = asyncio.Event()

    async def pause(*args, **kwargs):
        reviewed.set()
        await deleted.wait()
        return await start(*args, **kwargs)

    monkeypatch.setattr(runner, "start", pause)
    task = asyncio.create_task(manager.dispatch("workflow.run", {**remove, "request_id": "run"}))
    try:
        await asyncio.wait_for(reviewed.wait(), 5)
        assert (await manager.dispatch("workflow.delete", remove))["deleted"]
    finally:
        deleted.set()
    with pytest.raises(RemoteError) as stale_start:
        await task
    assert stale_start.value.code == "workflow_not_found"
    assert (await manager.dispatch("workflow.runs"))["total"] == 0
    assert not list(runner.root.iterdir())

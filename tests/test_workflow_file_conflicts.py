"""A decision authorizes one frozen file and one observed destination in one run."""
import asyncio
import hashlib

import pytest

from remote_mng.core import Manager
from remote_mng.errors import RemoteError
from remote_mng.workflow_files import WorkflowFiles
from test_workflow_places import LAB, place
from test_workflow_runner import WORK, definition, manager, step, wait_run  # noqa: F401


def choose(waiting, decision):
    item = waiting["steps"][0]
    return {"run_id": waiting["id"], "step_id": item["id"], "decision": decision,
            "expected_request_id": item["resource"]["request_id"], "conflict_id": item["conflict"]["id"]}


@pytest.mark.parametrize("legacy", [False, True])
async def test_review_changed_remote_then_replace_original_bytes_once(manager, tmp_path, legacy):  # noqa: F811
    project, target = tmp_path / "project", tmp_path / "device"
    project.mkdir()
    source = project / "build.pkg"
    source.write_bytes(b"reviewed")
    destination = target / ("renamed.pkg" if legacy else "build.pkg")
    args = {"workspace":"project", "destination":"/renamed.pkg"} if legacy else {"from_role":"project", "destination_dir":"/"}
    doc = definition(step("send", "transfer", role="lab", source="build.pkg", **args),
                     step("load", "remote", "load", role="lab", needs=["send"]), roles=[WORK, LAB])
    doc["version"] = 1 if legacy else 2
    runner, call = manager.workflows.runner, manager.workflows.call
    async with place(manager, "test", target, lambda command: 0) as commands:
        destination.write_bytes(b"before")
        original = await runner.start("review", doc, {"lab":"test", "project":str(project)}, {}, "once", 1)
        run = await wait_run(runner, original["id"], ["waiting"])
        first = choose(run, "overwrite")
        conflict = run["steps"][0]["conflict"]
        assert runner.list()["runs"][0]["conflict"] == {
            "step_id": "send", "step_number": 1, "label": "send", "destination_location": "test",
            "destination_path": "/" + destination.name}
        assert (conflict["source_sha256"], conflict["destination_sha256"]) == (
            hashlib.sha256(b"reviewed").hexdigest(), hashlib.sha256(b"before").hexdigest())
        assert conflict["destination_path"] == "/" + destination.name and not commands
        source.write_bytes(b"new build after pause")
        destination.write_bytes(b"another developer")
        await call("resolve-conflict", first)
        waiting = await wait_run(runner, run["id"], ["waiting"])
        second = choose(waiting, "overwrite")
        assert second["conflict_id"] != first["conflict_id"] and destination.read_bytes() == b"another developer"
        assert (await call("resolve-conflict", first))["steps"][0]["conflict"]["id"] == second["conflict_id"]
        with pytest.raises(RemoteError, match="其他选择"):
            await call("resolve-conflict", {**first, "decision":"keep"})
        await asyncio.gather(call("resolve-conflict", second), call("resolve-conflict", second))
        final = await wait_run(runner, run["id"])
        assert final["state"] == "succeeded" and commands == ["load"]
        assert destination.read_bytes() == b"reviewed"
        assert (await call("resolve-conflict", second))["id"] == run["id"]
        assert len(manager.store.list("transfer")) == 3  # conflict, refused stale overwrite, one confirmed write
        assert final["steps"][0]["conflict_resolution"]["decision"] == "overwrite"
        assert "conflict" not in runner.list()["runs"][0]
        assert "overwrite" not in doc["steps"][0]


@pytest.mark.parametrize("decision", ["keep", "overwrite"])
async def test_local_choice_persists_through_restart(tmp_path, monkeypatch, decision):
    project, target, home = tmp_path / "project", tmp_path / "target", tmp_path / "manager"
    project.mkdir()
    target.mkdir()
    (project / "image").write_bytes(b"frozen")
    output = target / "image"
    output.write_bytes(b"existing")
    doc = definition(step("send", "transfer", role="lab", from_role="project", source="image", destination_dir="."),
                     step("after", "report", "done", needs=["send"], when="settled"),
                     roles=[WORK, {"key":"lab", "label":"接收", "kind":"workspace"}])
    doc["version"] = 2
    instance = Manager(home)
    try:
        runner = instance.workflows.runner
        original = await runner.start("conflict", doc, {"project":str(project), "lab":str(target)}, {}, "commit", 1)
        waiting = await wait_run(runner, original["id"], ["waiting"])
        choice = choose(waiting, decision)
        # The choice is journaled but the process exits before scheduling the write.
        monkeypatch.setattr(runner, "_launch", lambda _id: None)
        await instance.workflows.call("resolve-conflict", choice)
        assert output.read_bytes() == b"existing"
    finally:
        await instance.close()
    (project / "image").unlink()
    instance = Manager(home)
    try:
        runner = instance.workflows.runner
        instance.workflows.resume_file_selections()
        done = await wait_run(runner, original["id"])
        if decision == "keep":
            assert done["state"] == "stopped" and done["steps"][1]["state"] == "skipped"
            assert output.read_bytes() == b"existing"
        else:
            assert done["state"] == "succeeded" and output.read_bytes() == b"frozen"
        duplicate = await instance.workflows.call("resolve-conflict", choice)
        assert duplicate["id"] == original["id"] and duplicate["state"] == done["state"]
    finally:
        await instance.close()


async def test_lost_overwrite_receipt_never_reuses_refusal_or_replays_write(manager, tmp_path, monkeypatch):  # noqa: F811
    project, target = tmp_path / "project", tmp_path / "remote"
    project.mkdir()
    (project / "file").write_bytes(b"send this")
    doc = definition(step("send", "transfer", role="lab", from_role="project", source="file", destination_dir="/"),
                     step("load", "remote", "load", role="lab", needs=["send"]), roles=[WORK, LAB])
    doc["version"] = 2
    runner = manager.workflows.runner
    async with place(manager, "test", target, lambda _: 0) as commands:
        (target / "file").write_bytes(b"existing")
        original = await runner.start("known", doc, {"lab":"test", "project":str(project)}, {}, "once", 1)
        waiting = await wait_run(runner, original["id"], ["waiting"])
        choice = choose(waiting, "overwrite")
        start, lookup = manager.transfer_start, manager.operation_request_get
        requests = []

        async def lost(*args, **kwargs):
            operation = await start(*args, **kwargs)
            requests.append(operation["request_id"])
            raise ConnectionResetError

        def not_visible(_id):
            raise RemoteError("not_found", "unavailable")

        monkeypatch.setattr(manager, "transfer_start", lost)
        monkeypatch.setattr(manager, "operation_request_get", not_visible)
        await manager.workflows.call("resolve-conflict", choice)
        unknown = await wait_run(runner, original["id"])
        assert unknown["state"] == "unknown" and not commands
        async with asyncio.timeout(10):
            while lookup(requests[0])["state"] == "running":
                await asyncio.sleep(.02)
        assert (target / "file").read_bytes() == b"send this"
        monkeypatch.setattr(manager, "operation_request_get", lookup)
        found = await manager.workflows.call("resolve-conflict", choice)
        assert found["steps"][0]["diagnostic"]["receipts"][0]["observed_state"] == "succeeded"
        assert found["state"] == "unknown" and len(requests) == 1 and not commands


@pytest.mark.parametrize("interruption", ["rebound", "stop", "unknown"])
async def test_old_choice_cannot_dispatch_after_binding_or_run_changes(manager, tmp_path, monkeypatch, interruption):  # noqa: F811
    project, target = tmp_path / "src", tmp_path / "dst"
    project.mkdir()
    target.mkdir()
    (project / "file").write_bytes(b"new")
    output = target / "file"
    output.write_bytes(b"original")
    doc = definition(step("send", "transfer", role="lab", from_role="project", source="file", destination_dir="."),
                     step("tail", "report", "finished", needs=["send"]),
                     roles=[WORK, {"key": "lab", "label": "接收", "kind": "workspace"}])
    doc["version"] = 2
    started, release = asyncio.Event(), asyncio.Event()
    runner = manager.workflows.runner
    if interruption == "unknown":
        from remote_mng.workflow_execution import StepExecutor
        execute = StepExecutor.execute
        doc["steps"].append(step("concurrent", "report", "observe"))

        async def independent(self, spec, record):
            if spec["id"] == "concurrent":
                await release.wait()
                return {"state": "unknown", "reason": "manager_interrupted"}
            return await execute(self, spec, record)

        monkeypatch.setattr(StepExecutor, "execute", independent)
    original = await runner.start("test", doc, {"lab": str(target), "project": str(project)}, {}, "run", 1)
    async with asyncio.timeout(10):
        while not (waiting := runner.get(original["id"]))["steps"][0].get("conflict"):
            await asyncio.sleep(.01)
    choice = choose(waiting, "overwrite")
    if interruption == "rebound":
        target.rename(tmp_path / "moved")
        target.mkdir()
        output.write_bytes(b"original")
        with pytest.raises(RemoteError, match="项目目录"):
            await manager.workflows.call("resolve-conflict", choice)
        await manager.workflows.call("resolve-conflict", {**choice, "decision": "keep"})
    elif interruption == "stop":
        deliver = WorkflowFiles.deliver

        async def before_dispatch(self, *args, **kwargs):
            started.set()
            await release.wait()
            return await deliver(self, *args, **kwargs)

        monkeypatch.setattr(WorkflowFiles, "deliver", before_dispatch)
        await manager.workflows.call("resolve-conflict", choice)
        await asyncio.wait_for(started.wait(), 5)
        await runner.stop(original["id"])
        release.set()
    else:
        release.set()
        await wait_run(runner, original["id"], ["unknown"])
        with pytest.raises(RemoteError):
            await manager.workflows.call("resolve-conflict", choice)
    done = await wait_run(runner, original["id"])
    assert done["state"] == ("unknown" if interruption == "unknown" else "stopped")
    assert output.read_bytes() == b"original" and done["steps"][1]["state"] == "skipped"

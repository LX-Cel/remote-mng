"""Shared workflow execution against real local processes and loopback channels."""

import asyncio
from contextlib import contextmanager
import hashlib
import json
import os
import signal
import threading

import pytest

from remote_mng.core import Manager
from remote_mng.errors import RemoteError
from remote_mng.config import atomic_json
from remote_mng import workflow_execution
from test_transports import ssh_target  # noqa: F401
from test_testing_journeys import lab  # noqa: F401
from test_jobs import client  # noqa: F401


WORK = {"key": "project", "label": "项目", "kind": "workspace"}
DEVICE = {"key": "board", "label": "设备", "kind": "device"}


def test_failed_snapshot_preserves_verified_copy_until_retry(tmp_path, monkeypatch):
    source = tmp_path / "built"
    source.write_bytes(b"rebuilt")
    destination = tmp_path / "frozen" / "artifact"
    destination.parent.mkdir()
    destination.write_bytes(b"original")

    @contextmanager
    def changed_after_read(path):
        with path.open("rb") as stream:
            yield stream
        raise RemoteError("invalid_workflow_package", "changed during copy")

    with monkeypatch.context() as patch:
        patch.setattr(workflow_execution, "open_project_file", changed_after_read)
        with pytest.raises(RemoteError, match="changed during copy"):
            workflow_execution.snapshot_file(source, destination)
    assert destination.read_bytes() == b"original"
    assert list(destination.parent.iterdir()) == [destination]
    receipt = workflow_execution.snapshot_file(source, destination)
    assert receipt["sha256"] == hashlib.sha256(b"rebuilt").hexdigest()
    assert destination.read_bytes() == b"rebuilt"


def step(id, kind, action=None, *, needs=(), when="success", **extra):
    role = (
        "project" if kind == "local" else "board" if kind in {"transfer", "session", "remote", "job"} else ""
    )
    result = {"id": id, "label": id, "role": role, "needs": list(needs), "when": when, "kind": kind, **extra}
    if action is not None:
        result["action"] = action
    return result


def definition(*steps, roles=(), requires=()):
    return {
        "format": "remote-mng.workflow",
        "version": 1,
        "name": "交付",
        "description": "",
        "roles": list(roles),
        "requires": list(requires),
        "steps": list(steps),
    }


async def wait_run(runner, id, states=("failed", "succeeded", "partial", "unknown", "stopped")):
    async with asyncio.timeout(15):
        while True:
            run = runner.get(id)
            if run["state"] in states:
                return run
            await asyncio.sleep(0.015)


@pytest.fixture
async def manager(tmp_path):
    instance = Manager(tmp_path / "home")
    try:
        yield instance
    finally:
        await instance.close()


async def test_legacy_preflight_stops_before_build_on_a_test_only_device(lab, tmp_path):  # noqa: F811
    manager, simulator, _ = lab
    call = manager.dispatch
    doc = definition(
        step("build", "local", "echo build"),
        step("use", "remote", "uname", needs=["build"]),
        roles=[WORK, DEVICE],
    )
    task = await call("workflow.save", {"definition": doc, "request_id": "create"})
    task = await call("workflow.bind", {"id": task["id"], "revision": task["revision"],
                                       "bindings": {"board": "sim-ssh", "project": str(tmp_path)},
                                       "request_id": "bind"})
    with pytest.raises(RemoteError) as denied:
        await call("workflow.preflight", {"id": task["id"], "revision": task["revision"]})
    assert denied.value.code == "test_managed_target"
    assert denied.value.details["business_input"] == "not_sent"
    assert denied.value.details["step_id"] == "use"
    assert (await call("workflow.runs"))["total"] == 0
    assert not simulator.commands


async def test_build_upload_in_empty_or_unrelated_project(manager, tmp_path, ssh_target):  # noqa: F811
    cfg, remote = ssh_target
    manager.config.put("lab", cfg)
    root = tmp_path / "unused checkout ' $(a)"
    root.mkdir()
    bundled = {
        "tools/build.py": "from pathlib import Path\nfrom helper import payload\nPath('ctp.bin').write_bytes(payload)\n",
        "tools/helper.py": "payload = b'new package'\n",
    }
    doc = definition(
        step("build", "local", script="tools/build.py", artifact="ctp.bin"),
        step(
            "upload",
            "transfer",
            needs=["build"],
            source="{{ steps.build.output }}",
            destination="/deployed.bin",
            workspace="project",
        ),
        step("done", "report", "准备完毕 {{ steps.upload.output }}", needs=["upload"]),
        roles=[WORK, DEVICE],
        requires=bundled,
    )
    runner = manager.workflows.runner
    args = ("delivery", doc, {"project": str(root), "board": "lab"}, bundled, "accept-1", 2)
    a, b = await asyncio.gather(runner.start(*args), runner.start(*args))
    assert a["id"] == b["id"]
    run = await wait_run(runner, a["id"])
    assert run["state"] == "succeeded", run
    proof = run["steps"][1]["evidence"]
    assert proof["sha256"] == hashlib.sha256(b"new package").hexdigest()
    assert proof["verification"] == "sha256"
    assert (remote / "deployed.bin").read_bytes() == (root / "ctp.bin").read_bytes() == b"new package"
    assert sorted(p.name for p in root.iterdir()) == ["ctp.bin"]
    assert runner.request_get("delivery", "accept-1")["id"] == run["id"]
    assert runner.list("delivery")["total"] == 1
    assert run["steps"][2]["output"] == "准备完毕 /deployed.bin"
    (root / "tools").mkdir()
    (root / "tools/build.py").write_text("raise RuntimeError('recipient file')", encoding="utf-8")
    doc2 = definition(
        step("build", "local", script="tools/build.py", artifact="ctp.bin"), roles=[WORK], requires=bundled
    )
    rerun = await runner.start("other", doc2, {"project": str(root)}, bundled, "confirm-2", 1)
    assert (await wait_run(runner, rerun["id"]))["state"] == "succeeded"
    assert (root / "tools/build.py").read_text() == "raise RuntimeError('recipient file')"
    with pytest.raises(RemoteError, match="请求编号") as err:
        await runner.start("delivery", doc2, {"project": str(root)}, bundled, "accept-1", 3)
    assert err.value.code == "request_conflict"


async def test_task_review_pins_the_project_script_actually_staged(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    script = project / "run.py"
    script.write_text("print('reviewed')", encoding="utf-8")
    manager = Manager(tmp_path / "state")
    try:
        spec = definition(step("ok", "confirm"), step("build", "local", needs=["ok"], script="run.py"),
                          roles=[WORK], requires=["run.py"])
        task = await manager.dispatch("workflow.save", {"definition": spec, "request_id": "save"})
        task = await manager.dispatch("workflow.bind", {"id": task["id"], "revision": task["revision"],
                                                      "bindings": {"project": str(project)}, "request_id": "bind"})
        fields = {"id": task["id"], "revision": task["revision"]}
        preview = await manager.dispatch("workflow.preflight", fields)
        assert preview["script_sha256"] == {"run.py": hashlib.sha256(script.read_bytes()).hexdigest()}
        script.write_text("print('changed')", encoding="utf-8")
        params = {**fields, "request_id": "run-once", "review_token": preview["review_token"]}
        with pytest.raises(RemoteError) as rejected:
            await manager.dispatch("workflow.run", params)
        assert rejected.value.code == "workflow_review_changed"
        assert rejected.value.details["business_input"] == "not_sent"
        assert (await manager.dispatch("workflow.runs", {"id": task["id"]}))["total"] == 0
        updated = await manager.dispatch("workflow.preflight", fields)
        started = await manager.dispatch("workflow.run", {**params, "review_token": updated["review_token"]})
        assert started["script_sha256"] == updated["script_sha256"]
    finally:
        await manager.close()


async def test_waiting_survives_restart_and_keeps_script_snapshot(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    script = root / "run.py"
    script.write_text("print('original')", encoding="utf-8")
    home = tmp_path / "state"
    manager = Manager(home)
    try:
        manager.config.put("lab", {"host": "127.0.0.1"})
        runner = manager.workflows.runner
        doc = definition(
            step("ok", "confirm", "开始"),
            step("build", "local", needs=["ok"], script="run.py"),
            roles=[WORK, DEVICE],
            requires=["run.py"],
        )
        bound = {"board": "lab", "project": str(root)}
        generation = manager.lifecycle.current("lab")
        args = ("test", doc, bound, {}, "r", 1)
        started = await runner.start(*args, target_generations={"board": generation})
        id = started["id"]
        await wait_run(runner, id, ["waiting"])
        assert runner.target_blockers("lab", generation)[0]["id"] == id
        assert runner.update_blockers()[0]["count"] == 1
        with pytest.raises(RemoteError) as exc:
            await runner.start("wrong", doc, bound, {}, "r", 1, target_generations={"board": "old"})
        assert exc.value.code == "target_binding_changed"
    finally:
        await manager.close()
    script.write_text("raise RuntimeError('changed')", encoding="utf-8")
    manager = Manager(home)
    try:
        runner = manager.workflows.runner
        assert runner.request_get("test", "r")["state"] == "waiting"
        await runner.approve(id, "ok")
        await runner.approve(id, "ok")
        final = await wait_run(runner, id)
        assert final["state"] == "succeeded", final
        assert final["steps"][1]["output"] == "original"
        assert not runner.update_blockers() and not runner.target_blockers("lab", generation)
    finally:
        await manager.close()


async def test_pending_confirmation_is_visible_while_an_independent_step_runs(manager, tmp_path, monkeypatch):
    runner = manager.workflows.runner
    started = asyncio.Event()
    release = asyncio.Event()
    execute = runner._one

    async def hold_step(executor, spec, item):
        started.set()
        await release.wait()
        await execute(executor, spec, item)

    monkeypatch.setattr(runner, "_one", hold_step)
    doc = definition(step("review", "confirm", "核对"), step("build", "local", "echo ready"), roles=[WORK])
    run = await runner.start("parallel", doc, {"project": str(tmp_path)}, {}, "parallel-once", 1)
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        current = runner.get(run["id"])
        assert current["state"] == "running" and [item["state"] for item in current["steps"]] == ["waiting", "running"]
        pending, count = runner.pending_decisions()
        assert count == 1 and pending[0]["workflow_run_id"] == run["id"]
        assert pending[0]["decision"] == {"step_id": "review", "label": "review", "kind": "confirm"}
        approved = await runner.approve(run["id"], "review")
        assert approved["state"] == "running"
        assert runner.pending_decisions() == ([], 0)
    finally:
        release.set()
    assert (await wait_run(runner, run["id"]))["state"] == "succeeded"


async def test_interpolation_passes_hostile_output_as_one_argument(manager, tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    value = "two 'quotes' \" here $(touch unexpected) ; * more"
    script = {"emit.py": "print(" + repr(value) + ")\n"}
    first = step("emit", "local", script="emit.py")
    command = (
        'Write-Output "{{steps.emit.output}}"' if os.name == "nt" else "printf '%s' '{{steps.emit.output}}'"
    )
    doc = definition(
        first,
        step("reuse", "local", command, needs=["emit"]),
        step("invalid", "local", "echo prefix{{steps.emit.output}}", needs=["emit"]),
        roles=[WORK],
        requires=script,
    )
    runner = manager.workflows.runner
    result = await runner.start("f", doc, {"project": str(root)}, script, "one", 1)
    final = await wait_run(runner, result["id"])
    assert final["state"] == "partial", final
    assert final["steps"][1]["output"] == value
    assert final["steps"][2]["error"]["code"] == "invalid_workflow_step"
    assert not (root / "unexpected").exists()


async def test_task_and_local_locations_commit_together_with_one_receipt(manager, ssh_target):  # noqa: F811
    manager.config.put("lab", ssh_target[0])
    generation = manager.target_check_binding("lab")["target_generation"]
    save = {"definition": definition(step("check", "remote", "uname -a"), roles=[DEVICE]),
            "bindings": {"board": "lab"}, "expected_target_generations": {"board": generation},
            "request_id": "save-and-bind"}
    with pytest.raises(RemoteError) as problem:
        await manager.dispatch("workflow.save", {**save, "expected_target_generations": {"board": "old"}})
    assert problem.value.code == "target_binding_changed"
    assert (await manager.dispatch("workflow.list"))["total"] == 0
    task = await manager.dispatch("workflow.save", save)
    assert task["revision"] == 1 and task["bindings"] == save["bindings"]
    assert task["binding_generations"] == save["expected_target_generations"]
    assert (await manager.dispatch("workflow.save", save))["duplicate"]
    assert (await manager.dispatch("workflow.runs"))["total"] == 0
    with pytest.raises(RemoteError, match="新建"):
        await manager.dispatch("workflow.save", {**save, "id": task["id"], "revision": 1, "request_id": "edit"})
    assert (await manager.dispatch("workflow.get", {"id": task["id"]}))["revision"] == 1


@pytest.mark.parametrize("command", ["uname -a", "uname -a && true"])
async def test_repeat_reviewed_read_checks_latest_success_and_exact_binding(manager, ssh_target, command):  # noqa: F811
    call = manager.dispatch
    cfg, _ = ssh_target
    manager.config.put("lab", cfg)
    spec = definition(step("check", "remote", command), roles=[DEVICE])
    task = await call("workflow.save", {"definition": spec, "request_id": "create"})
    task = await call("workflow.bind", {"id": task["id"], "revision": task["revision"],
                                       "bindings": {"board": "lab"}, "request_id": "bind"})
    fields = {"id": task["id"], "revision": task["revision"]}
    plan = await call("workflow.preflight", fields)
    assert not plan.get("repeat_of")
    await call("console.call", {"action": "target.rename", "params": {
        "name": "lab", "display_name": "验证板 A", "expected_target_generation": manager.lifecycle.current("lab")}})
    reviewed = await call("workflow.preflight", fields)
    assert reviewed["device_display_names"] == {"board": "验证板 A"}
    directory = await call("workflow.list", {"query": "验证板 a", "summary": True})
    assert directory["total"] == 1
    card = directory["workflows"][0]
    assert card["devices"] == ["lab"] and card["target_display_names"] == {"lab": "验证板 A"}
    assert "bindings" not in card and "generations" not in card
    assert reviewed["review_token"] == plan["review_token"]
    assert reviewed["steps"][0]["location"] == "lab"
    first = await call("workflow.run", {**fields, "request_id": "one", "review_token": plan["review_token"]})
    assert (await wait_run(manager.workflows.runner, first["id"]))["state"] == "succeeded"
    assert (await call("workflow.status", {"run_id": first["id"]}))["device_display_names"] == reviewed["device_display_names"]
    plan = await call("workflow.preflight", fields)
    row = (await call("workflow.list", {"summary": True}))["workflows"][0]
    repeat = {**fields, "request_id": "two", "repeat_from": first["id"]}
    if command == "uname -a":
        assert row["repeatable"] and plan["repeat_of"] == first["id"]
        second = await call("workflow.run", repeat)
        assert (await wait_run(manager.workflows.runner, second["id"]))["state"] == "succeeded"
        assert (await call("workflow.run", repeat))["id"] == second["id"]
        with pytest.raises(RemoteError, match="重新核对"):
            await call("workflow.run", {**repeat, "request_id": "concurrent"})
        repeat = {**repeat, "repeat_from": second["id"], "request_id": "three"}
        manager.config.put("lab", {**cfg, "connect_timeout": 12})
        assert not (await call("workflow.preflight", fields)).get("repeat_of")
    else:
        assert not row.get("repeatable") and not plan.get("repeat_of")
    with pytest.raises(RemoteError) as rejected:
        await call("workflow.run", repeat)
    assert rejected.value.code == "workflow_review_changed"
    assert rejected.value.details["business_input"] == "not_sent"


async def test_remote_failure_branches_and_stop(manager, ssh_target):  # noqa: F811
    cfg, _ = ssh_target
    manager.config.put("lab", cfg)
    runner = manager.workflows.runner
    doc = definition(
        step("check", "remote", "check-result"),
        step("next", "report", needs=["check"]),
        step("diagnostic", "report", needs=["check"], when="failure"),
        roles=[DEVICE],
    )
    run = await runner.start("f", doc, {"board": "lab"}, {}, "once", 1)
    final = await wait_run(runner, run["id"])
    assert final["state"] == "partial", final
    assert [s["state"] for s in final["steps"]] == ["failed", "skipped", "succeeded"]
    assert final["steps"][0]["evidence"]["exit_code"] == 7
    assert manager.store.read(final["steps"][0]["resource"]["operation_id"])["data"] == "output\n"
    hold = definition(
        step("hold", "confirm"), step("write", "remote", "check-result", needs=["hold"]), roles=[DEVICE]
    )
    pending = await runner.start("hold", hold, {"board": "lab"}, {}, "once", 1)
    await wait_run(runner, pending["id"], ["waiting"])
    await runner.stop(pending["id"])
    stopped = await wait_run(runner, pending["id"])
    assert stopped["state"] == "stopped"
    assert all(s["state"] == "skipped" for s in stopped["steps"])


async def test_session_steps_reuse_foreground_and_release_control(lab):  # noqa: F811
    manager, simulator, _ = lab
    config = manager.config.read()
    config["testing"]["devices"] = {}
    atomic_json(manager.config.path, config)
    runner = manager.workflows.runner
    doc = definition(
        step("enter", "session", "ctp", expect="CTP> ", timeout=5),
        step("leave", "session", "exit", expect="BMC# ", session_from="enter", needs=["enter"], timeout=5),
        roles=[DEVICE],
    )
    result = await runner.start("session", doc, {"board": "sim-ssh"}, {}, "once", 1)
    run = await wait_run(runner, result["id"])
    assert run["state"] == "succeeded", run
    enter, leave = run["steps"]
    sid = enter["resource"]["session_id"]
    assert leave["resource"]["session_id"] == sid and simulator.commands.count("ctp") == 1
    assert "control_token" not in json.dumps(run)
    assert manager.session_step_get(sid, enter["resource"]["request_id"])["written"]
    owner = await manager.session_claim(sid)
    await manager.session_close(sid, owner["control_token"])


async def test_uncertain_submission_keeps_receipt_and_never_replays(manager, monkeypatch):
    manager.config.put("loopback", {"host": "127.0.0.1"})
    runner = manager.workflows.runner
    submitted = []

    async def lost(target, command, **kwargs):
        submitted.append(kwargs["job_id"])
        raise RemoteError("transport_lost", "lost", {"operation_id": "original", "outcome": "unknown"})

    monkeypatch.setattr(manager, "job_start", lost)
    doc = definition(
        step("start", "job", "fake"),
        step("after", "job", "later", needs=["start"], when="settled"),
        roles=[DEVICE],
    )
    args = ("f", doc, {"board": "loopback"}, {}, "same", 1)
    first = await runner.start(*args)
    run = await wait_run(runner, first["id"])
    assert run["state"] == "unknown" and run["steps"][1]["state"] == "skipped", run
    original = run["steps"][0]["resource"]
    assert original["operation_id"] == "original" and original["job_id"] == submitted[0]
    assert "retryable_step" not in run
    with pytest.raises(RemoteError, match="无法按这次"):
        await runner.retry(run["id"], "start", original["request_id"])
    assert (await runner.start(*args))["id"] == first["id"] and len(submitted) == 1


async def test_manager_interrupted_after_dispatch_keeps_one_original_process(tmp_path):
    home, project = tmp_path / "state", tmp_path / "project"
    project.mkdir()
    script = {
        "run.py": "from pathlib import Path\nfrom time import sleep\n"
        "with Path('invocations').open('a') as f: f.write('X')\nsleep(30)\n"
    }
    doc = definition(
        step("start", "local", script="run.py"),
        step("after", "report", needs=["start"], when="settled"),
        roles=[WORK],
        requires=script,
    )
    args = ("f", doc, {"project": str(project)}, script, "recall", 1)
    manager = Manager(home)
    try:
        runner = manager.workflows.runner
        id = (await runner.start(*args))["id"]
        async with asyncio.timeout(10):
            while not (project / "invocations").is_file():
                await asyncio.sleep(0.01)
    finally:
        await manager.close()
    manager = Manager(home)
    try:
        runner = manager.workflows.runner
        run = await runner.start(*args)
        assert run["id"] == id and run["state"] == "unknown"
        one, two = run["steps"]
        assert one["state"] == "unknown" and two["state"] == "skipped"
        assert manager.store.get(one["resource"]["operation_id"])["state"] == "unknown"
        assert (project / "invocations").read_text() == "X"
        assert runner.get(id)["definition"] == doc
    finally:
        await manager.close()


async def test_replaced_target_after_confirmation_cannot_receive_input(manager, monkeypatch):
    manager.config.put("lab", {"host": "127.0.0.1", "port": 13272})
    runner = manager.workflows.runner
    doc = definition(
        step("hold", "confirm"), step("send", "remote", "payload", needs=["hold"]), roles=[DEVICE]
    )
    generation = manager.lifecycle.current("lab")
    run = await runner.start(
        "f", doc, {"board": "lab"}, {}, "once", 1, target_generations={"board": generation}
    )
    await wait_run(runner, run["id"], ["waiting"])
    sent = []

    async def rejected_if_called(*args, **kwargs):
        sent.append(args)
        raise RuntimeError

    monkeypatch.setattr(manager, "exec_start", rejected_if_called)
    with pytest.raises(RemoteError) as protected:
        manager.config.put("lab", {"host": "127.0.0.1", "port": 13273})
    assert protected.value.code == "target_in_use"
    # An external editor can bypass the normal UI/CLI guard. Re-check the
    # original binding at dispatch even when the alias itself still exists.
    document = manager.config.read()
    document["targets"]["lab"]["port"] = 13273
    atomic_json(manager.config.path, document)
    await runner.approve(run["id"], "hold")
    final = await wait_run(runner, run["id"])
    assert final["state"] == "failed" and final["steps"][1]["error"]["code"] == "target_binding_changed"
    assert not sent


async def test_real_detached_job_receipt_and_logs(manager, client, monkeypatch):  # noqa: F811
    manager.config.put("lab", {"host": "127.0.0.1", "helper_dir": client.helper_dir})
    runner = manager.workflows.runner
    # The helper is installed in a private Linux temporary directory, with a
    # new real POSIX shell for each connection, including the status query.
    monkeypatch.setattr(manager, "jobs", lambda target: client)
    script = {"tools/probe.sh": "printf 'detached evidence'\n"}
    doc = definition(
        step("start", "job", script="tools/probe.sh", timeout=8), roles=[DEVICE], requires=script
    )
    args = ("saved", doc, {"board": "lab"}, script, "submit", 1)
    run = await runner.start(*args)
    final = await wait_run(runner, run["id"])
    assert final["state"] == "succeeded", json.dumps(final["steps"], ensure_ascii=False)
    resource = final["steps"][0]["resource"]
    assert (await client.logs(resource["job_id"]))["data"] == "detached evidence"
    assert manager.store.get(resource["operation_id"])["state"] == "succeeded"
    assert (await runner.start(*args))["id"] == run["id"]


@pytest.mark.parametrize(
    ("reason", "observed", "expected"),
    [
        ("missing_exit_record", "succeeded", "succeeded"),
        ("process_identity_changed", "failed", "failed"),
        ("missing_exit_record", "unknown", "unknown"),
        ("process_identity_changed", "unknown", "unknown"),
        ("host_restarted", None, "unknown"),
        ("corrupt_exit_record", None, "unknown"),
    ],
)
async def test_legacy_helper_exit_sample_only_observes_original_id(
    manager, monkeypatch, reason, observed, expected
):
    manager.config.put("lab", {"host": "127.0.0.1"})
    starts, reads = [], []

    class Helper:
        async def start(self, command, *, job_id, **kwargs):
            starts.append(job_id)
            return {"job_id": job_id, "state": "unknown", "reason": reason}

        async def status(self, job_id):
            reads.append(job_id)
            assert observed is not None
            if observed == "unknown":
                return {"job_id": job_id, "state": "unknown", "reason": reason}
            return {"job_id": job_id, "state": observed, "exit_code": 0 if observed == "succeeded" else 7}

    monkeypatch.setattr(manager, "jobs", lambda target: Helper())
    runner = manager.workflows.runner
    doc = definition(step("job", "job", "approved"), roles=[DEVICE])
    run = await runner.start("f", doc, {"board": "lab"}, {}, "submit", 1)
    result = await wait_run(runner, run["id"])
    (record,) = result["steps"]
    id = record["resource"]["job_id"]
    assert result["state"] == expected and record["state"] == expected
    assert starts == [id] and reads == ([id] if observed else [])
    assert record["evidence"]["reason"] == (reason if expected == "unknown" else None)
    assert record["evidence"]["prior_reason"] == (reason if observed else None)


@pytest.mark.parametrize("same_name", [False, True])
async def test_explicit_upload_uses_frozen_shared_dependency(manager, ssh_target, tmp_path, same_name):  # noqa: F811
    target, remote = ssh_target
    manager.config.put("lab", target)
    project = tmp_path / "different project"
    project.mkdir()
    relative = "tools/shared.sh"
    if same_name:
        (project / "tools").mkdir()
        (project / relative).write_bytes(b"local-only\n")
    content = b"#!/bin/sh\nprintf attached\n"
    doc = definition(
        step("copy", "transfer", workspace="project", source=relative, destination="/shared.sh"),
        roles=[WORK, DEVICE],
        requires=[relative],
    )
    runner = manager.workflows.runner
    run = await runner.start(
        "copy", doc, {"project": str(project), "board": "lab"}, {relative: content.decode()}, "once", 1
    )
    final = await wait_run(runner, run["id"])
    assert final["state"] == "succeeded", final
    assert (remote / "shared.sh").read_bytes() == content
    assert final["steps"][0]["evidence"]["sha256"] == hashlib.sha256(content).hexdigest()
    if same_name:
        assert (project / relative).read_bytes() == b"local-only\n"
    else:
        assert list(project.iterdir()) == []


@pytest.mark.parametrize("reason", ["stop_requested", "prior_result_unknown"])
async def test_dispatch_barrier_after_waiting_for_local_lock_copy_or_login(
    manager,
    ssh_target,  # noqa: F811
    tmp_path,
    monkeypatch,
    reason,
):
    cfg, remote = ssh_target
    manager.config.put("lab", cfg)
    project = tmp_path / "project"
    project.mkdir()
    (project / "source.txt").write_bytes(b"data")
    runner = manager.workflows.runner
    lock = asyncio.Lock()
    runner.workspace_locks[project] = lock
    await lock.acquire()
    copy_started, login_done, submitted = asyncio.Event(), asyncio.Event(), asyncio.Event()
    allow_copy, allow_input, allow_receipt = threading.Event(), asyncio.Event(), asyncio.Event()
    loop = asyncio.get_running_loop()
    snapshot = workflow_execution.snapshot_file
    open_session = manager.session_open

    def gated_copy(source, dest):
        loop.call_soon_threadsafe(copy_started.set)
        assert allow_copy.wait(timeout=10)
        return snapshot(source, dest)

    async def gated_login(*args, **kwargs):
        opened = await open_session(*args, **kwargs)
        login_done.set()
        await allow_input.wait()
        return opened

    async def submitted_job(*args, **kwargs):
        submitted.set()
        await allow_receipt.wait()
        if reason == "prior_result_unknown":
            raise RemoteError(
                "lost_receipt", "original job outcome unknown", {"operation_id": "original-ref"}
            )
        return {"state": "succeeded", "operation_id": "original-ref", "exit_code": 0}

    monkeypatch.setattr(workflow_execution, "snapshot_file", gated_copy)
    monkeypatch.setattr(manager, "session_open", gated_login)
    monkeypatch.setattr(manager, "job_start", submitted_job)
    scripts = {"write.py": "from pathlib import Path\nPath('unexpected').touch()\n"}
    doc = definition(
        step("build", "local", script="write.py"),
        step("copy", "transfer", workspace="project", source="source.txt", destination="/unexpected"),
        step("input", "session", "unexpected", expect="unexpected", timeout=2),
        step("dispatched", "job", "existing operation"),
        roles=[WORK, DEVICE],
        requires=scripts,
    )
    try:
        run = await runner.start("gated", doc, {"project": str(project), "board": "lab"}, scripts, "one", 1)
        async with asyncio.timeout(8):
            await asyncio.gather(copy_started.wait(), login_done.wait(), submitted.wait())
            if reason == "stop_requested":
                await runner.stop(run["id"])
            else:
                allow_receipt.set()
                while runner.get(run["id"])["steps"][3]["state"] != "unknown":
                    await asyncio.sleep(0)
    finally:
        lock.release()
        allow_copy.set()
        allow_input.set()
        allow_receipt.set()
    final = await wait_run(runner, run["id"])
    assert final["state"] == ("stopped" if reason == "stop_requested" else "unknown")
    build, copy, shell, accepted = final["steps"]
    for pending in (build, copy, shell):
        assert (pending["state"], pending["reason"]) == ("skipped", reason)
        assert pending["evidence"]["business_input"] == "not_sent"
        assert "operation_id" not in pending["resource"]
    assert not (project / "unexpected").exists() and not (remote / "unexpected").exists()
    assert not manager.store.list("session_step")
    assert accepted["resource"]["operation_id"] == "original-ref"
    assert accepted["state"] == ("succeeded" if reason == "stop_requested" else "unknown")
    # Login succeeded before stopping. Preserve the actual session/receipt so
    # another client can take control, even though the input was never sent.
    sid = shell["resource"]["session_id"]
    owner = await manager.session_claim(sid)
    await manager.session_close(sid, owner["control_token"])


async def test_checked_command_keeps_directory_and_environment_and_stops_on_failure(manager, tmp_path):
    workspace = tmp_path / "project"
    nested = workspace / "first" / "second"
    nested.mkdir(parents=True)
    if os.name == "nt":
        action = "cd second\n$env:RMG_NOTE='ready'\nSet-Content seen $env:RMG_NOTE\ncmd /c exit 17\nSet-Content unexpected x"
        legacy = "cmd /c exit 17\ncmd /c exit 0"
    else:
        action = "cd second\nexport RMG_NOTE=ready\nprintf %s \"$RMG_NOTE\" > seen\nsh -c 'exit 17'\ntouch unexpected"
        legacy = "false\ntrue"
    runner = manager.workflows.runner
    doc = definition(step("build", "local", action, cwd="first", command_mode="checked"),
                     step("after", "report", needs=["build"]), roles=[WORK])
    original = await runner.start("checked", doc, {"project": str(workspace)}, {}, "submit", 1)
    done = await wait_run(runner, original["id"])
    build, after = done["steps"]
    assert done["state"] == "failed" and after["state"] == "skipped"
    assert build["evidence"]["exit_code"] == 17
    assert "line 4" in build["evidence"]["stderr"]
    assert (nested / "seen").read_text().strip() == "ready"
    assert not (nested / "unexpected").exists()
    doc = definition(step("raw", "local", legacy), roles=[WORK])
    previous = await runner.start("legacy", doc, {"project": str(workspace)}, {}, "submit", 1)
    assert (await wait_run(runner, previous["id"]))["state"] == "succeeded"
    for action, state in (("exit 0\necho should-not-run", "failed"), ("echo ready\nexit 0\n", "succeeded")):
        doc = definition(step("finish", "local", action, command_mode="checked"), roles=[WORK])
        new = await runner.start("exit", doc, {"project": str(workspace)}, {}, state, 1)
        assert (await wait_run(runner, new["id"]))["state"] == state


@pytest.mark.skipif(os.name == "nt", reason="POSIX background process and descriptor inheritance")
async def test_checked_step_returns_while_detached_service_is_alive(manager, tmp_path):
    action = "sleep 30 </dev/null >/dev/null 2>&1 &\nprintf '%s' \"$!\" > service.pid\nkill -0 \"$!\"\nprintf ready"
    doc = definition(step("start", "local", action, command_mode="checked"), roles=[WORK])
    runner = manager.workflows.runner
    run = await runner.start("service", doc, {"project": str(tmp_path)}, {}, "once", 1)
    pid_file = tmp_path / "service.pid"
    try:
        done = await asyncio.wait_for(wait_run(runner, run["id"]), timeout=5)
        assert done["state"] == "succeeded"
        assert done["steps"][0]["output"] == "ready"
        os.kill(int(pid_file.read_text()), 0)
    finally:
        if pid_file.exists():
            try:
                os.kill(int(pid_file.read_text()), signal.SIGTERM)
            except ProcessLookupError:
                pass


@pytest.mark.skipif(os.name == "nt", reason="The loopback SSH command fixture runs POSIX commands on Linux")
async def test_checked_remote_uses_same_shell_and_preserves_output_and_exit(manager, tmp_path, ssh_target):  # noqa: F811
    cfg, _ = ssh_target
    manager.config.put("lab", {**cfg, "shell": "posix"})
    sub = tmp_path / "sub"
    sub.mkdir()
    action = "cd sub\nexport RMG_TEST=ready\nprintf '%s' \"$RMG_TEST\" > receipt\nfalse\nprintf wrong > replay"
    runner = manager.workflows.runner
    doc = definition(step("deploy", "remote", action, command_mode="checked", cwd=str(tmp_path)), roles=[DEVICE])
    run = await runner.start("remote", doc, {"board": "lab"}, {}, "once", 1)
    done = await wait_run(runner, run["id"])
    assert done["state"] == "failed" and done["steps"][0]["evidence"]["exit_code"] == 1
    assert (sub / "receipt").read_text() == "ready" and not (sub / "replay").exists()


async def test_retry_resumes_same_failed_step_without_replaying_prefix(manager, tmp_path):
    from remote_mng.workflows import Workflows

    project = tmp_path / "project"
    project.mkdir()
    scripts = {
        "prefix.py": "from pathlib import Path\np=Path('prefix'); p.write_text(p.read_text()+'x' if p.exists() else 'x')",
        "check.py": ("from pathlib import Path\np=Path('count'); p.write_text(p.read_text()+'x' if p.exists() else 'x')\n"
                     "raise SystemExit(0 if Path('ready').exists() else 4)"),
        "finish.py": "from pathlib import Path\nPath('finish').write_text('done')",
    }
    for name, code in scripts.items():
        (project / name).write_text(code)
    doc = definition(step("prefix", "local", script="prefix.py"), step("verify", "local", script="check.py", needs=["prefix"]),
                     step("finish", "local", script="finish.py", needs=["verify"]), roles=[WORK], requires=list(scripts))
    service = manager.workflows
    saved = await service.call("save", {"definition": doc, "request_id": "save"})
    bound = await service.call("bind", {"id": saved["id"], "revision": saved["revision"], "bindings": {"project": str(project)}})
    run = await service.call("run", {"id": saved["id"], "revision": bound["revision"], "request_id": "original"})
    rid = run["id"]
    first = await wait_run(service.runner, rid)
    prefix, verify, finish = first["steps"]
    assert finish["state"] == "skipped" and "resource" not in finish
    assert verify["resource"]["request_id"] == first["retryable_step"]["request_id"]
    params = {"run_id": rid, "step_id": "verify", "expected_request_id": verify["resource"]["request_id"]}
    # A second retry must refer to a newly observed failure, not a stale click on the first attempt.
    a, b = await asyncio.gather(service.call("retry", params), service.call("retry", params))
    assert a["id"] == b["id"] == rid
    second = await wait_run(service.runner, rid)
    assert len(second["steps"][1]["attempts"]) == 1 and second["steps"][0] == prefix
    repeated = await service.call("retry", params)
    assert repeated["retryable_step"] == second["retryable_step"] and (project / "count").read_text() == "xx"
    # A new manager instance reads all evidence from SQLite and the frozen scripts.
    await service.close()
    service = Workflows(manager)
    try:
        (project / "ready").touch()
        (project / "check.py").write_text("raise SystemExit(55)")
        params["expected_request_id"] = second["retryable_step"]["request_id"]
        again = await service.call("retry", params)
        assert again["id"] == rid
        final = await wait_run(service.runner, rid)
        assert final["state"] == "succeeded" and "retryable_step" not in final
        assert final["steps"][0] == prefix and final["steps"][2]["state"] == "succeeded"
        attempts = final["steps"][1]["attempts"]
        assert [a["evidence"]["exit_code"] for a in attempts] == [4, 4]
        assert len({s["resource"]["request_id"] for s in [*attempts, final["steps"][1]]}) == 3
        assert (project / "prefix").read_text() == "x" and (project / "count").read_text() == "xxx"
        assert (project / "finish").is_file()
        assert (await service.call("retry", params))["state"] == "succeeded"
    finally:
        await service.close()


async def test_retry_rejects_rebound_flow_and_unknown_attempt(manager, tmp_path):
    manager.config.put("board", {"host": "127.0.0.1"})
    doc = definition(step("broken", "local", "exit 4"), roles=[WORK, DEVICE])
    service = manager.workflows
    saved = await service.call("save", {"definition": doc, "request_id": "s"})
    bindings = {"project": str(tmp_path), "board": "board"}
    bound = await service.call("bind", {"id": saved["id"], "revision": 1, "bindings": bindings})
    run = await service.call("run", {"id": saved["id"], "revision": bound["revision"], "request_id": "r"})
    done = await wait_run(service.runner, run["id"])
    old = done["steps"][0]
    params = {"run_id": done["id"], "step_id": old["id"], "expected_request_id": "other"}
    with pytest.raises(RemoteError, match="无法按这次"):
        await service.call("retry", params)
    params["expected_request_id"] = old["resource"]["request_id"]
    await service.call("save", {"id": saved["id"], "revision": bound["revision"], "request_id": "edit",
                                "definition": {**doc, "description": "changed"}})
    with pytest.raises(RemoteError, match="绑定已修改"):
        await service.call("retry", params)
    assert service.runner.get(done["id"])["steps"] == [old]

"""Shared workflow execution against real local processes and loopback channels."""

import asyncio
import hashlib
import json
import os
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

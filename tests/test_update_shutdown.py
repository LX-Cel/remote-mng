"""Updates close owned work, retain evidence and coalesce repeated shutdown requests."""
# ruff: noqa: F811 -- pytest injects imported fixtures by their original names.
import asyncio
import json
import os
import subprocess
import sys

import pytest

from remote_mng.core import Manager
from remote_mng.client import Client
from remote_mng.config import Config
from remote_mng.errors import RemoteError
from remote_mng.update_ownership import process_stamp
from remote_mng.updates import _is_running
from test_transports import ssh_target  # noqa: F401
from test_testing_engine import lab, wait_phase  # noqa: F401
from test_workflow_runner import definition, step, WORK


UPDATE_ID = "a" * 32


@pytest.fixture
async def manager(tmp_path, ssh_target):
    instance = Manager(tmp_path / "state")
    yield instance
    if instance.update_shutdown:
        await asyncio.wait_for(instance.update_shutdown.task, 15)
    await asyncio.wait_for(instance.close(), 10)


async def test_update_ends_agent_and_developer_sessions_once_and_preserves_logs(manager, ssh_target):
    target, _ = ssh_target
    manager.config.put("lab", target)
    first = await manager.session_open("lab")
    second = await manager.session_open("lab", controller="developer:browser-update-test")
    assert manager.update_readiness()["blockers"] == [{"code": "active_sessions", "count": 2,
                                                        "ids": sorted([first["id"], second["id"]])}]
    await manager.session_write(first["id"], "retained-output", first["control_token"], newline=True)
    await manager.session_wait(first["id"], "retained-output")
    stopped = asyncio.Event()
    receipt = manager.shutdown_for_update(UPDATE_ID, stopped.set)
    assert receipt["state"] == "closing"
    assert manager.shutdown_for_update("b" * 32, stopped.set)["id"] == UPDATE_ID
    assert len(await manager.dispatch("session.list")) == 2
    with pytest.raises(RemoteError) as error:
        await manager.dispatch("session.write", {"id": first["id"], "data": "later",
                                                  "control_token": first["control_token"]})
    assert error.value.code == "update_in_progress"
    assert error.value.details["update_id"] == UPDATE_ID
    await asyncio.wait_for(manager.update_shutdown.task, 15)
    assert stopped.is_set() and not manager.sessions
    saved = json.loads((manager.config.home / "updates" / f"shutdown-{UPDATE_ID}.json").read_text())
    assert saved["state"] == "completed"
    assert saved["manager_pid"] and saved["manager_started"]
    assert {item["id"] for item in saved["sessions"]} == {first["id"], second["id"]}
    for sid in (first["id"], second["id"]):
        record = manager.session_get(sid)
        assert record["state"] == "closed"
        assert record["disconnect"]["code"] == "update_shutdown"
        assert record["disconnect"]["update_id"] == UPDATE_ID
    assert "retained-output" in manager.session_read(first["id"])["data"]


@pytest.mark.parametrize("acknowledged", [True, False])
async def test_update_cancels_tests_once_and_keeps_missing_ack_unknown(lab, monkeypatch, acknowledged):
    manager, terminals = lab
    if not acknowledged:
        # Only the absent reply needs an accelerated timer. Exercise the
        # real grace period when the simulator has sent an acknowledgement.
        monkeypatch.setattr("remote_mng.update_shutdown.GRACE_SECONDS", 0.3)
    active = manager.testing.submit("board", "smoke", {"outcome": "SILENT"}, "active")
    await wait_phase(manager, active["id"], "observing")
    queued = manager.testing.submit("board", "smoke", {}, "queued")
    terminal = terminals[0]
    original = terminal.write

    async def write(data):
        if not acknowledged and data.startswith("CANCEL "):
            terminal.writes.append(data)
            return
        await original(data)

    terminal.write = write
    stopped = asyncio.Event()
    manager.shutdown_for_update(UPDATE_ID, stopped.set)
    manager.shutdown_for_update(UPDATE_ID, stopped.set)
    await asyncio.wait_for(manager.update_shutdown.task, 10)
    assert stopped.is_set()
    assert manager.update_shutdown.record["state"] == "completed"
    assert terminal.writes.count(f"CANCEL {active['id']}\n") == 1
    assert manager.testing.get(queued["id"])["state"] == "cancelled"
    assert all(queued["id"] not in text for text in terminal.writes)
    run = manager.testing.get(active["id"])
    assert run["state"] == ("cancelled" if acknowledged else "needs_attention")
    if not acknowledged:
        assert run["reason"] == "update_shutdown" and run["verdict"] == "unknown"
    assert not manager.sessions


async def test_update_stops_local_workflow_and_skips_unstarted_steps(manager, tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    scripts = {"wait.py": "import time\nprint('child-started', flush=True)\ntime.sleep(60)\n"}
    doc = definition(step("running", "local", script="wait.py"),
                     step("later", "local", "echo should-not-run", needs=["running"]),
                     roles=[WORK], requires=scripts)
    runner = manager.workflows.runner
    run = await runner.start("update-test", doc, {"project": str(root)}, scripts, "run-once", 1)
    async with asyncio.timeout(10):
        while not (pid := runner.get(run["id"])["steps"][0].get("resource", {}).get("pid")):
            await asyncio.sleep(.02)
    assert process_stamp(pid)
    stopped = asyncio.Event()
    manager.shutdown_for_update(UPDATE_ID, stopped.set)
    await asyncio.wait_for(manager.update_shutdown.task, 15)
    assert manager.update_shutdown.record["state"] == "completed"
    assert manager.update_shutdown.record["workflows"] == [
        {"id": run["id"], "state": "unknown", "reason": "update_shutdown"},
    ]
    assert not _is_running(pid)
    result = runner.get(run["id"])
    assert result["state"] == "unknown"
    assert result["reason"] == "update_shutdown"
    assert result["steps"][0]["state"] == "unknown"
    assert result["steps"][1]["state"] == "skipped"
    assert result["steps"][1]["reason"] == "update_shutdown"


@pytest.mark.parametrize("via_rpc", [True, False])
async def test_update_cancels_inflight_open_and_rejects_new_work(manager, monkeypatch, via_rpc):
    entered = asyncio.Event()

    async def opening(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr("remote_mng.transports.open_terminal", opening)
    manager.config.put("lab", {"host": "127.0.0.1"})
    request = asyncio.create_task(
        manager.dispatch("session.open", {"target": "lab", "request_id": "opening"}) if via_rpc
        else manager.session_open("lab", request_id="opening"),
    )
    await entered.wait()
    manager.shutdown_for_update(UPDATE_ID, lambda: None)
    await asyncio.wait_for(manager.update_shutdown.task, 5)
    assert request.cancelled()
    assert manager.opening == 0 and not manager.sessions
    assert manager.operation_request_get("opening")["state"] == "unknown"
    with pytest.raises(RemoteError) as error:
        await manager.dispatch("session.open", {"target": "lab"})
    assert error.value.code == "update_in_progress"


async def test_configured_exit_is_sent_once_and_unconfirmed_exit_still_closes(lab, monkeypatch):
    manager, terminals = lab
    monkeypatch.setattr("remote_mng.update_shutdown.GRACE_SECONDS", 0.1)
    with manager.testing.internal():
        opened = await manager.session_open("board", profile={"exit": "leave-application", "exit_prompt": "shell> $"})
    terminal = terminals[0]
    stopped = asyncio.Event()
    manager.shutdown_for_update(UPDATE_ID, stopped.set)
    manager.shutdown_for_update(UPDATE_ID, stopped.set)
    await asyncio.wait_for(manager.update_shutdown.task, 5)
    assert terminal.writes.count("leave-application\n") == 1
    assert manager.session_get(opened["id"])["state"] == "closed"
    assert manager.update_shutdown.record["sessions"][0]["exit_outcome"] == "unknown"
    assert manager.update_shutdown.record["state"] == "completed" and stopped.is_set()


@pytest.mark.parametrize("waiting_for_prompt", [False, True])
async def test_shutdown_reuses_already_dispatched_leave_over_ssh(manager, ssh_target, monkeypatch, waiting_for_prompt):
    target, _ = ssh_target
    manager.config.put("lab", target)
    monkeypatch.setattr("remote_mng.update_shutdown.GRACE_SECONDS", 0.1)
    profile = {"exit": "leave-application"}
    if waiting_for_prompt:
        profile.update(exit_prompt="unseen-outer-prompt", timeout=30)
    opened = await manager.session_open("lab", profile=profile)
    terminal = manager.sessions[opened["id"]].terminal
    write = terminal.write
    writes = []

    async def write_over_ssh(data):
        writes.append(data)
        await write(data)

    monkeypatch.setattr(terminal, "write", write_over_ssh)
    leave = asyncio.create_task(manager.session_leave(opened["id"], opened["control_token"]))
    try:
        async with asyncio.timeout(5):
            while "leave-application" not in manager.session_read(opened["id"])["data"]:
                await asyncio.sleep(.01)
        if waiting_for_prompt:
            assert not leave.done()
        else:
            assert (await leave)["written"]
        intent = manager.session_get(opened["id"])["last_leave"]
        manager.shutdown_for_update(UPDATE_ID, lambda: None)
        await asyncio.wait_for(manager.update_shutdown.task, 5)
        assert manager.update_shutdown.record["state"] == "completed"
        # The loopback PTY and handler both echo input, so observe actual SSH
        # writes rather than treating repeated output as repeated commands.
        assert writes == ["leave-application\n"]
        record = manager.session_get(opened["id"])
        assert record["last_leave"] == intent
        assert record["input_generation"] == intent["input_generation"]
        assert record["state"] == "closed"
    finally:
        leave.cancel()
        await asyncio.gather(leave, return_exceptions=True)


async def test_live_connections_are_reported_for_process_cleanup_when_close_fails(manager, ssh_target, monkeypatch):
    target, _ = ssh_target
    manager.config.put("lab", target)
    await manager.session_open("lab")

    async def cannot_close(*args, **kwargs):
        raise RemoteError("connection_close_unconfirmed", "fixture close failure")

    monkeypatch.setattr(manager, "close_session_resources", cannot_close)
    stopped = asyncio.Event()
    manager.shutdown_for_update(UPDATE_ID, stopped.set)
    await asyncio.wait_for(manager.update_shutdown.task, 5)
    assert stopped.is_set()
    assert manager.update_shutdown.record["state"] == "failed"
    assert manager.update_shutdown.record["sessions"][0]["outcome"] == "process_exit_required"


async def test_authenticated_shutdown_rpc_persists_receipt_and_exits_manager(tmp_path, ssh_target):
    target, _ = ssh_target
    state = tmp_path / "rpc-state"
    Config(state).put("lab", target)
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "remote_mng", "--home", str(state), "server", "run",
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    try:
        client = Client(state, autostart=False)
        async with asyncio.timeout(10):
            while not await client.healthy(client.info()):
                assert process.returncode is None
                await asyncio.sleep(.05)
        info = client.info()
        opened = await client.request(info, "session.open", {"target": "lab"})
        result = await client.request(info, "server.update.shutdown", {"update_id": UPDATE_ID})
        assert result["state"] == "closing" and result["manager_pid"] == info["pid"]
        await asyncio.wait_for(process.wait(), 15)
        assert process.returncode == 0
        receipt = json.loads((state / "updates" / f"shutdown-{UPDATE_ID}.json").read_text())
        assert receipt["state"] == "completed"
        assert receipt["sessions"][0]["id"] == opened["id"]
        assert receipt["sessions"][0]["state"] == "closed"
        assert not client.info_path.exists()
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()

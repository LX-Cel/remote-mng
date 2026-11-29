import asyncio
from unittest.mock import AsyncMock

import pytest

from remote_mng.client import Client
from remote_mng.core import Manager
from remote_mng.daemon import run as run_daemon
from remote_mng.errors import RemoteError
from remote_mng.session_identity import caller_scope
from test_shared_terminal_cli import Terminal


AGENT = {"kind": "agent", "id": "claude-owning-conversation", "name": "Claude Code"}
OTHER = {"kind": "agent", "id": "claude-other-conversation", "name": "Claude Code"}
TAB = "developer:console-window-one"


@pytest.fixture
async def terminal_session(tmp_path, monkeypatch):
    manager = Manager(tmp_path)
    manager.config.put("board", {"host": "example.invalid"})
    terminal = Terminal()
    connect = AsyncMock(return_value=terminal)
    monkeypatch.setattr("remote_mng.transports.open_terminal", connect)
    with caller_scope(AGENT):
        opened = await manager.shared_terminal.ensure("board")
    try:
        yield manager, opened["id"], terminal, connect
    finally:
        await manager.close()


async def wait_return(manager, id, *, actor=AGENT, seconds=10):
    with caller_scope(actor):
        return await manager.dispatch("session.shared.wait-return", {"id": id, "wait": seconds})


async def test_wait_and_return_are_read_only_until_original_agent_claims(terminal_session):
    manager, id, terminal, connect = terminal_session
    human = await manager.session_claim(id, force=True, controller=TAB)
    before = await manager.session_observe(id)
    browser = asyncio.create_task(manager.session_observe(id, offset=before["output"]["next_offset"],
                                                          after_event=before["next_event"], wait=10))
    await asyncio.sleep(0)
    waiting = asyncio.create_task(wait_return(manager, id))
    try:
        observed = await asyncio.wait_for(browser, 1)
        assert observed["session"]["handoff"] == {"state": "held", "waiting": True, "returned_at": None,
                                                  "acknowledged_at": None}
        assert manager.active_requests == 0
        assert not terminal.writes
        released = await manager.session_release(id, human["control_token"])
        assert released["handoff"]["state"] == "returned"
        assert released["handoff"]["waiting"] is True
        result = await asyncio.wait_for(waiting, 1)
        assert result["session_id"] == id and result["state"] == "ready"
        assert result["handoff"]["returned_at"] == released["control_changed_at"]
        assert result["handoff"]["acknowledged_at"] >= result["handoff"]["returned_at"]
        assert result["handoff"]["waiting"] is False
        assert manager.session_get(id)["control_state"] == "unclaimed"
        with caller_scope(AGENT):
            resumed = await manager.shared_terminal.ensure("board", id)
        assert resumed["id"] == id and resumed["handoff"]["state"] == "resumed"
        assert resumed["controller_source"]["id"] == AGENT["id"]
        assert not terminal.writes and connect.call_count == 1
    finally:
        for task in (browser, waiting):
            task.cancel()
        await asyncio.gather(browser, waiting, return_exceptions=True)


async def test_wait_catches_prior_return_and_rechecks_current_human_owner(terminal_session):
    manager, id, terminal, _ = terminal_session
    human = await manager.session_claim(id, force=True, controller=TAB)
    first = await manager.session_release(id, human["control_token"])
    assert first["handoff"]["waiting"] is False
    caught = await wait_return(manager, id, seconds=0)
    assert caught["handoff"]["returned_at"] == first["control_changed_at"]
    assert caught["state"] == "ready"
    human = await manager.session_claim(id, force=True, controller=TAB)
    waiting = asyncio.create_task(wait_return(manager, id))
    try:
        await asyncio.sleep(0)
        release = await manager.session_release(id, human["control_token"])
        human = await manager.session_claim(id, force=True, controller=TAB)
        await asyncio.sleep(0)
        assert not waiting.done()
        current = await wait_return(manager, id, seconds=0)
        assert current["state"] == "waiting" and current["handoff"]["returned_at"] is None
        returned = await manager.session_release(id, human["control_token"])
        observed = await asyncio.wait_for(waiting, 1)
        assert observed["state"] == "ready"
        assert observed["handoff"]["returned_at"] == returned["control_changed_at"] > release["control_changed_at"]
        assert not terminal.writes
    finally:
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)


async def test_unrelated_agent_cannot_wait_and_abandon_is_not_return(terminal_session):
    manager, id, terminal, _ = terminal_session
    human = await manager.session_claim(id, force=True, controller=TAB)
    with pytest.raises(RemoteError, match="owns this terminal") as wrong:
        await wait_return(manager, id, actor=OTHER)
    assert wrong.value.code == "shared_session_busy"
    await manager.session_release(id, human["control_token"], resume=False)
    held = await wait_return(manager, id, seconds=0)
    assert held["state"] == "waiting" and held["handoff"]["returned_at"] is None
    await manager.session_claim(id, force=True, controller=TAB)
    manager.sessions[id].control_expires_at = 0
    timed_out = await wait_return(manager, id, seconds=0)
    assert timed_out["handoff"]["state"] == "held" and timed_out["state"] == "waiting"
    assert not terminal.writes


async def test_waiter_cancellation_and_stale_target_do_not_authorize_input(terminal_session):
    manager, id, terminal, connect = terminal_session
    human = await manager.session_claim(id, force=True, controller=TAB)
    waiting = asyncio.create_task(wait_return(manager, id))
    try:
        await asyncio.sleep(0)
        assert manager.session_get(id)["handoff"]["waiting"] is True
    finally:
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
    assert manager.session_get(id)["handoff"]["waiting"] is False
    manager.config.put("board", {"host": "example.invalid", "cols": 100})
    await manager.session_release(id, human["control_token"])
    with pytest.raises(RemoteError) as stale:
        await wait_return(manager, id, seconds=0)
    assert stale.value.code == "session_target_changed"
    assert not terminal.writes and connect.call_count == 1


async def test_wait_reports_original_terminal_disconnection(terminal_session):
    manager, id, terminal, connect = terminal_session
    human = await manager.session_claim(id, force=True, controller=TAB)
    waiting = asyncio.create_task(wait_return(manager, id))
    try:
        await asyncio.sleep(0)
        await manager.session_close(id, human["control_token"])
        result = await asyncio.wait_for(waiting, 1)
        assert result["session_id"] == id and result["state"] == "disconnected"
        assert (await wait_return(manager, id, seconds=0))["state"] == "disconnected"
        assert not terminal.writes and connect.call_count == 1
    finally:
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)


async def test_interrupted_command_remains_original_receipt_when_next_step_resumes(terminal_session):
    manager, id, terminal, connect = terminal_session
    sleep_command = "sleep 20"
    original_write = terminal.write

    async def hold_foreground(data):
        if sleep_command in data or data == "\x03":
            terminal.writes.append(data)
        else:
            await original_write(data)

    terminal.write = hold_foreground

    async def run(command, request_id, **options):
        with caller_scope(AGENT):
            return await manager.shared_terminal.run("board", command, request_id, session_id=id, **options)

    running = asyncio.create_task(run(sleep_command, "pause"))
    try:
        async with asyncio.timeout(2):
            while not any(sleep_command in item for item in terminal.writes):
                await asyncio.sleep(0.01)
        foreground = manager.session_get(id)
        human = await manager.session_takeover(id, True, TAB, foreground["control_changed_at"], interrupt=True,
                                             expected_operation_id=foreground["shell"]["active_operation"],
                                             expected_input_generation=foreground["input_generation"])
        assert human["interrupt"]["outcome"] == "sent"
        await manager.session_release(id, human["control_token"])
        interrupted = await asyncio.wait_for(running, 1)
        assert interrupted["state"] == "unknown" and interrupted["reason"] == "interrupted"
        assert (await wait_return(manager, id, seconds=0))["handoff"]["state"] == "returned"
        continued = await run("package-fixture", "package", confirm_posix=True)
        assert continued["session_id"] == id and continued["state"] == "succeeded"
        assert (await run(sleep_command, "pause")) == interrupted
        assert sum(sleep_command in item for item in terminal.writes) == 1
        assert terminal.writes.count("\x03") == 1
        assert sum("package-fixture" in item for item in terminal.writes) == 1
        assert connect.call_count == 1
    finally:
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)


async def test_lost_rpc_caller_clears_waiter_without_releasing_human(terminal_session, monkeypatch):
    manager, id, terminal, _ = terminal_session
    monkeypatch.setattr("remote_mng.daemon.Manager", lambda _home: manager)
    await manager.session_claim(id, force=True, controller=TAB)
    client = Client(manager.config.home, autostart=False)
    client.caller = AGENT
    daemon = asyncio.create_task(run_daemon(manager.config.home))
    waiting = None
    try:
        async with asyncio.timeout(5):
            while not client.info():
                await asyncio.sleep(0.01)
        waiting = asyncio.create_task(client.call("session.shared.wait-return", {"id": id, "wait": 20}))
        async with asyncio.timeout(5):
            while not manager.session_get(id)["handoff"]["waiting"]:
                await asyncio.sleep(0.01)
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
        async with asyncio.timeout(3):
            while manager.session_get(id)["handoff"]["waiting"]:
                await asyncio.sleep(0.01)
        assert manager.session_get(id)["controller"] == TAB
        assert not terminal.writes
        assert (await client.call("server.stop"))["stopping"]
        await asyncio.wait_for(daemon, 3)
    finally:
        for task in (waiting, daemon):
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

import asyncio
import json
import re
from unittest.mock import AsyncMock, call

import pytest

from remote_mng.cli import build_parser, dispatch, main
from remote_mng.core import Manager
from remote_mng.errors import RemoteError
from remote_mng.session_identity import caller_scope


class Terminal:
    initial_output = "lab@board:~$ "

    def __init__(self):
        self.output = asyncio.Queue()
        self.writes = []

    async def read(self, n):
        return await self.output.get()

    async def write(self, data):
        self.writes.append(data)
        nonce = re.search(r"RMG:([0-9a-f]+):", data)
        if nonce and "'READY'" in data:
            self.output.put_nowait(f"\x1eRMG:{nonce[1]}:READY:hi:0:1\x1f")
        elif nonce:
            self.output.put_nowait(f"\x1eRMG:{nonce[1]}:BEGIN\x1factual echo\r\n"
                                   f"\x1eRMG:{nonce[1]}:END:0:hi:0:1\x1flab@board:~$ ")

    async def close(self):
        self.output.put_nowait("")


@pytest.fixture
async def workbench(tmp_path, monkeypatch):
    manager = Manager(tmp_path)
    manager.config.put("board", {"host": "example.invalid"})
    connections = []

    def open_terminal(*args, **kwargs):
        terminal = Terminal()
        connections.append(terminal)
        return terminal

    monkeypatch.setattr("remote_mng.transports.open_terminal", AsyncMock(side_effect=open_terminal))

    class Client:
        def __init__(self, home, *, autostart):
            self.caller = None

        async def call(self, method, params):
            with caller_scope(self.caller):
                return await manager.dispatch(method, params)

    monkeypatch.setattr("remote_mng.cli.Client", Client)
    monkeypatch.delenv("RMG_CLIENT_ID", raising=False)
    monkeypatch.delenv("RMG_CLIENT_NAME", raising=False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "thread-one")

    async def cli(*args):
        return await dispatch(build_parser().parse_args(["--json", "session", *args]))

    try:
        yield manager, cli, connections
    finally:
        await manager.close()


async def test_claude_default_session_reuses_connection_and_original_request(workbench):
    manager, cli, connections = workbench
    command = ("run", "board", "printf 'actual echo\\n'", "--request-id", "check")
    first, duplicate = await asyncio.gather(cli(*command), cli(*command))
    assert first == duplicate
    assert first["created_by"] == {"kind": "agent", "id": "claude-thread-one", "name": "Claude Code"}
    id = first["session_id"]
    second = await cli("run", "board", "pwd", "--request-id", "show-directory")
    assert second["session_id"] == id
    assert first["observation"]["data"] == "actual echo\r\n"
    assert await cli("run-get", "board", "check") == first
    assert (await cli("shared", "board"))["id"] == id
    assert len(connections) == 1
    assert len(connections[0].writes) == 3  # Attestation and two unique commands.
    observed = await manager.session_observe(id)
    events = [item for item in observed["events"] if item.get("request_id") == "check"]
    assert any(event.get("command") == "printf 'actual echo\\n'" for event in events)
    with pytest.raises(RemoteError) as exc:
        await cli("run", "board", "different", "--request-id", "check")
    assert exc.value.code == "request_conflict"


async def test_explicit_shared_open_stable_request_and_scoped_selection(workbench):
    manager, cli, connections = workbench
    main = await cli("shared", "board")
    args = ("shared", "board", "--new", "--request-id", "parallel-shell")
    extra = await cli(*args)
    repeat = await cli(*args)
    assert extra["id"] == repeat["id"] != main["id"]
    assert repeat["duplicate"] and "control_token" not in repeat
    assert len(connections) == 2
    result = await cli("run", "board", "pwd", "--session", extra["id"], "--request-id", "parallel-pwd")
    assert result["session_id"] == extra["id"] and result["exit_code"] == 0
    assert not connections[0].writes
    with pytest.raises(RemoteError, match="request_id"):
        await cli("shared", "board", "--new")
    assert len(manager.sessions) == 2

    with pytest.raises(RemoteError) as ambiguous:
        await cli("shared", "board")
    assert ambiguous.value.code == "shared_session_ambiguous"
    held = await manager.session_claim(main["id"], controller="developer:handoff-held-human", force=True)
    assert (await cli(*args))["duplicate"]
    with pytest.raises(RemoteError) as waiting:
        await cli("shared", "board", "--new", "--request-id", "avoid-handoff")
    assert waiting.value.code == "developer_control" and waiting.value.details["session_id"] == main["id"]
    assert len(connections) == 2
    await manager.session_release(main["id"], held["control_token"])


async def test_human_new_tab_preserves_conversations_only_bound_terminal(workbench):
    manager, cli, connections = workbench
    original = await cli("shared", "board")
    await manager.session_open("board", controller="developer:another-terminal", shared=True)
    result = await cli("run", "board", "pwd", "--request-id", "same-conversation")
    assert result["session_id"] == original["id"]
    assert connections[0].writes and not connections[1].writes


async def test_developer_handoff_keeps_session_and_blocks_automatic_input(workbench, monkeypatch):
    manager, cli, connections = workbench
    opened = await manager.session_open("board", controller="developer:shared-console-one", shared=True)
    id, token = opened["id"], opened["control_token"]
    command = ("run", "board", "pwd", "--request-id", "check")
    with pytest.raises(RemoteError) as exc:
        await cli(*command)
    assert exc.value.code == "developer_control" and exc.value.details["session_id"] == id
    assert not connections[0].writes
    await manager.session_write(id, "human input", token, raw=True)
    await manager.session_release(id, token)
    with pytest.raises(RemoteError) as exc:
        await cli(*command)
    assert exc.value.code == "shell_confirmation_required"
    assert connections[0].writes == ["human input"]
    result = await cli(*command, "--confirm-posix")
    assert result["session_id"] == id and result["exit_code"] == 0
    assert len(connections) == 1
    human = await manager.session_claim(id, controller="developer:shared-console-one", force=True)
    await manager.session_release(id, human["control_token"])
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "other-thread")
    with pytest.raises(RemoteError) as exc:
        await cli("run", "board", "pwd", "--request-id", "other")
    assert exc.value.code == "shared_session_busy"
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "thread-one")
    assert (await cli("run", "board", "pwd", "--request-id", "again"))["session_id"] == id


async def test_ambiguity_and_stale_device_never_open_a_hidden_replacement(workbench):
    manager, cli, connections = workbench
    old = await manager.session_open("board", controller="developer:shared-console-one", shared=True)
    other = await manager.session_open("board", controller="developer:shared-console-two", shared=True)
    for opened in (old, other):
        await manager.session_release(opened["id"], opened["control_token"])
    command = ("run", "board", "pwd", "--request-id", "check")
    with pytest.raises(RemoteError) as exc:
        await cli(*command)
    assert exc.value.code == "shared_session_ambiguous"
    assert set(exc.value.details["session_ids"]) == {old["id"], other["id"]}
    result = await cli(*command, "--session", old["id"])
    assert result["session_id"] == old["id"]
    manager.config.put("board", {"host": "example.invalid", "cols": 100})
    with pytest.raises(RemoteError) as exc:
        await cli("run", "board", "pwd", "--request-id", "new")
    assert exc.value.code == "session_target_changed"
    for opened in (old, other):
        await manager.close_session_resources(manager.live_session(opened["id"]))
    manager.config.put("board", {"host": "replacement.invalid"})
    with pytest.raises(RemoteError) as stale:
        await cli(*command)
    assert stale.value.code == "target_binding_changed"
    assert await cli("run-get", "board", "check") == result
    assert len(connections) == 2 and not connections[1].writes


async def test_browser_open_reuses_agent_terminal_without_taking_control(workbench):
    manager, cli, connections = workbench
    terminal = await cli("shared", "board")
    binding = manager.target_check_binding("board")
    observed = await manager.shared_terminal.open_developer("board", "developer:shared-console-one", 30, **{
        "expected_target_generation": binding["target_generation"],
        "expected_target_config_fingerprint": binding["target_config_fingerprint"],
    })
    assert observed["id"] == terminal["id"] and observed["controller"] == "agent"
    assert "control_token" not in observed
    assert len(connections) == 1


async def test_task_tracks_shared_command_without_saving_control_token(workbench):
    manager, cli, connections = workbench
    manager.taskbook.create("build", "Check remote directory", "board")
    result = await cli("run", "board", "pwd", "--request-id", "check", "--task", "build", "--step-id", "directory")
    assert result["state"] == "succeeded" and result["_task"]["step_id"] == "directory"
    task = await manager.taskbook.get("build")
    step, = task["steps"]
    assert step["resource"]["id"] == result["session_id"]
    assert step["resource"]["operation_id"] == result["id"]
    assert "control_token" not in step["result"]
    assert len(connections[0].writes) == 2


async def test_wait_return_wakes_on_explicit_release_without_terminal_input(workbench):
    manager, cli, connections = workbench
    opened = await cli("shared", "board")
    id = opened["id"]
    human = await manager.session_claim(id, controller="developer:shared-console-one", force=True)
    ready = asyncio.create_task(cli("wait-return", id, "--wait-timeout", "1"))
    await asyncio.sleep(0)
    assert not ready.done()
    assert not connections[0].writes
    assert (await cli("wait-return", id, "--wait-timeout", "0"))["state"] == "waiting"
    await manager.session_release(id, human["control_token"])
    receipt = await ready
    assert receipt["session_id"] == id
    assert receipt["state"] == "ready"
    assert receipt["handoff"]["returned_at"] is not None
    assert not connections[0].writes
    result = await cli("run", "board", "pwd", "--request-id", "after-browser-release", "--session", id)
    assert result["session_id"] == id and result["state"] == "succeeded"


@pytest.fixture
def fake_client(monkeypatch):
    rpc = AsyncMock()

    class Client:
        def __init__(self, home, *, autostart):
            self.caller = None

        call = rpc

    monkeypatch.setattr("remote_mng.cli.Client", Client)
    return rpc


async def test_handoff_polling_is_bounded_and_never_switches_session(fake_client):
    polling = {"session_id": "mine", "state": "waiting"}
    ready = {"session_id": "mine", "state": "ready"}
    fake_client.side_effect = [polling, ready]
    args = build_parser().parse_args(["session", "wait-return", "mine", "--wait-timeout", "30"])
    assert await dispatch(args) == ready
    assert fake_client.await_args_list == [call("session.shared.wait-return", {"id": "mine", "wait": 20})] * 2


def test_handoff_wait_timeout_preserves_human_hold(fake_client, capsys):
    async def wait(method, params):
        assert method == "session.shared.wait-return" and params["id"] == "mine"
        await asyncio.sleep(params["wait"])
        return {"session_id": "mine", "state": "waiting"}

    fake_client.side_effect = wait
    assert main(["--json", "session", "wait-return", "mine", "--wait-timeout", "0.025"]) == 124
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["state"] == "waiting" and receipt["wait_timed_out"] is True


async def test_interrupted_run_returns_original_receipt_with_handoff_without_replay(fake_client):
    original = {"id": "command-one", "session_id": "mine", "state": "unknown", "reason": "interrupted"}
    handoff = {"session_id": "mine", "state": "ready", "handoff": {"state": "returned", "returned_at": 7.0}}
    fake_client.side_effect = [original, handoff]
    args = build_parser().parse_args(["session", "run", "board", "pwd", "--request-id", "cmd-one",
                                    "--session", "mine", "--handoff-wait", "30"])
    assert await dispatch(args) == {**original, "handoff_wait": handoff}
    assert [item.args[0] for item in fake_client.await_args_list] == ["session.shared.run", "session.shared.wait-return"]
    assert fake_client.await_args_list[-1] == call("session.shared.wait-return", {"id": "mine", "wait": 20})


async def test_not_sent_run_waits_and_retains_error_without_dispatching_again(fake_client):
    blocked = RemoteError("developer_control", "The developer holds this terminal",
                          {"session_id": "mine", "business_input": "not_sent"})
    handoff = {"session_id": "mine", "state": "ready", "handoff": {"state": "returned", "returned_at": 7.0}}
    fake_client.side_effect = [blocked, handoff]
    args = build_parser().parse_args(["session", "run", "board", "pwd", "--request-id", "cmd-one",
                                    "--session", "mine", "--handoff-wait", "30"])
    with pytest.raises(RemoteError) as exc:
        await dispatch(args)
    assert exc.value.code == blocked.code
    assert exc.value.details == {**blocked.details, "handoff_wait": handoff}
    assert [item.args[0] for item in fake_client.await_args_list] == ["session.shared.run", "session.shared.wait-return"]

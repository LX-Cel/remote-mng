"""Authenticated local control paired to one live pipe. All terminals are simulated."""
# ruff: noqa: F811 -- lab is a pytest fixture.
import asyncio
import json
from itertools import count
import sys
from unittest.mock import AsyncMock

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from remote_mng.client import Client
from remote_mng.core import Manager
from remote_mng.daemon import run as run_daemon
from remote_mng.dashboard import install_dashboard
from test_shared_terminal_cli import Terminal
from remote_mng.editor_channel import PROTOCOL
from test_console_api import TOKEN, headers
from test_session_idle_input import first, handback, ordinary
from test_terminal_handoff_tracking import lab, queue_args, run  # noqa: F401

RPC = "rpc-" + "z" * 40
AUTH = {"Authorization": "Bearer " + RPC, "X-Editor-Window": "ab" * 8, "X-Editor-Environment": "ssh"}
ROUTE = "/ui/api/editor-channels"


@pytest.fixture
async def console(lab):
    app = web.Application()
    install_dashboard(app, lab[0], TOKEN, lambda: {}, editor_token=RPC)
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        yield client


async def editor(lab, console):
    ws = await console.ws_connect("/editor/v1/" + lab[2], protocols=(PROTOCOL,), headers=AUTH)
    seq = count(1)

    async def request(action, params=None):
        number = next(seq)
        await ws.send_json({"seq": number, "action": action, "params": params or {}})
        result = await asyncio.wait_for(ws.receive_json(), 3)
        assert result["seq"] == number
        assert not any(value in json.dumps(result) for value in ("control_token", TOKEN, RPC))
        controller = lab[0].live_session(lab[2]).controller or ""
        if controller.startswith("developer:"):
            assert controller.removeprefix("developer:") not in json.dumps(result)
        return result

    request.close = ws.close
    return request


async def decide(client, ticket, action="approve"):
    response = await client.post(ROUTE, headers=headers(client), json={"id": ticket["id"], "action": action})
    return await response.json()


async def test_real_pipe_unclaimed_terminal_and_disconnect(tmp_path, monkeypatch):
    manager = Manager(tmp_path)
    manager.config.put("board", {"host": "example.invalid"})
    binding = manager.target_check_binding("board")
    client = Client(tmp_path, autostart=False)
    monkeypatch.setattr("remote_mng.daemon.Manager", lambda _home: manager)
    terminal = Terminal()
    monkeypatch.setattr("remote_mng.transports.open_terminal", AsyncMock(return_value=terminal))
    daemon = asyncio.create_task(run_daemon(tmp_path))
    child = None

    async def cli(*args):
        return await asyncio.create_subprocess_exec(
            sys.executable, "-m", "remote_mng", "--json", "--home", str(tmp_path), "--no-autostart", *args,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, stdin=asyncio.subprocess.PIPE)

    try:
        async with asyncio.timeout(30):
            while not client.info():
                await asyncio.sleep(.01)
            args = ("session", "open", "board", "--unclaimed", "--expected-generation", binding["target_generation"],
                    "--expected-fingerprint", binding["target_config_fingerprint"], "--request-id", "editor-open")
            child = await cli(*args)
            raw, _ = await child.communicate()
            opened = json.loads(raw)
            assert "control_token" not in opened and opened.get("control_state") == "unclaimed", opened.get("error")
            sid = opened["id"]
            assert len(manager.sessions) == 1 and opened["shared"] and not terminal.writes
            child = await cli("editor", "--session", sid, "--window", "ab" * 8, "--environment", "wsl")
            assert json.loads(await child.stdout.readline()) == {"ready": 1}
            for seq, action in enumerate(("observe", "pair", "status"), 1):
                child.stdin.write(json.dumps({"seq": seq, "action": action}).encode() + b"\n")
                await child.stdin.drain()
                value = json.loads(await child.stdout.readline())
                assert value["seq"] == seq and "control_token" not in str(value)
                if action == "observe":
                    assert value["result"]["session"]["id"] == sid
                else:
                    assert value["result"]["state"] == "pending" and value["result"]["host_kind"] == "wsl"
            child.stdin.close()
            assert await child.wait() == 0 and not terminal.writes
            assert manager.live_session(sid).controller is None
            assert (await client.call("server.stop"))["stopping"]
            await daemon
    finally:
        if child is not None and child.returncode is None:
            child.kill()
            await child.wait()
        daemon.cancel()
        await asyncio.gather(daemon, return_exceptions=True)


async def test_no_programmatic_approval_or_browser_websocket(lab, console):
    for bad in ({"Origin": "http://127.0.0.1"}, {"Authorization": "Bearer " + TOKEN}, {"Authorization": ""}):
        with pytest.raises(aiohttp.WSServerHandshakeError) as exc:
            await console.ws_connect("/editor/v1/" + lab[2], protocols=(PROTOCOL,), headers={**AUTH, **bad})
        assert exc.value.status == 403
    pipe = await editor(lab, console)
    initial = (await pipe("observe"))["result"]["session"]
    ticket = (await pipe("pair"))["result"]
    assert ticket["state"] == "pending" and ticket["session"] == lab[2]
    assert not (await pipe("approve", {"id": ticket["id"]})).get("result")
    assert (await pipe("input", first(initial)))["error"]["code"] == "editor_unpaired"
    bad = {**headers(console), "Authorization": "Bearer " + RPC}
    assert (await console.post(ROUTE, headers=bad, json={"id": ticket["id"], "action": "approve"})).status == 401
    assert (await decide(console, ticket, "reject"))["result"]["state"] == "rejected"
    assert (await decide(console, ticket))["error"]["code"] == "editor_expired"
    new = (await pipe("pair"))["result"]
    assert new["id"] != ticket["id"] and not (await decide(console, ticket))["ok"]
    await pipe.close()
    assert not (await decide(console, new))["ok"]
    assert len(lab[1].writes) == 1


async def test_pair_does_not_claim_racing_writers_recover_one_receipt_then_revoke(lab, console):
    manager, terminal, sid, _ = lab
    pipes = [await editor(lab, console), await editor(lab, console)]
    before = manager.live_session(sid).token
    tickets = [(await pipe("pair"))["result"] for pipe in pipes]
    assert len((await (await console.get(ROUTE, headers=headers(console))).json())["result"]["channels"]) == 2
    for ticket in tickets:
        assert (await decide(console, ticket))["result"]["state"] == "paired"
        assert not (await decide(console, ticket))["ok"]
    assert manager.live_session(sid).token == before
    initial = (await pipes[0]("observe"))["result"]["session"]
    replies = await asyncio.gather(*(pipe("input", first(initial, request_id="key" + str(i)))
                                     for i, pipe in enumerate(pipes)))
    assert sum("result" in result for result in replies) == 1, replies
    winner = int("result" in replies[1])
    sent = replies[winner]["result"]
    pipe = pipes[winner]
    assert (await pipe("input-get", {"request_id": "key" + str(winner)}))["result"] == sent
    assert (await pipe("observe"))["result"]["session"]["owned_by_requester"]
    assert (await decide(console, tickets[winner], "revoke"))["ok"]
    assert (await pipe("input", ordinary(sent, "lost", "x")))["error"]["code"] == "editor_unpaired"
    assert terminal.writes[1:] == ["手动输入"]
    assert manager.live_session(sid).developer_hold
    for item in pipes:
        await item.close()


async def test_smart_release_needs_review_and_keeps_input_private(lab, console):
    pipe = await editor(lab, console)
    assert (await decide(console, (await pipe("pair"))["result"]))["ok"]
    current = (await pipe("observe"))["result"]["session"]
    sent = (await pipe("input", first(current)))["result"]
    assert (await pipe("heartbeat", {"expected_control_changed_at": sent["control_changed_at"]}))["result"]
    blocked = (await pipe("release", handback(sent)))["result"]
    assert not blocked["released"] and blocked["review"]["pending_input"]
    result = await pipe("release", handback(sent, confirmation=blocked["review"]["confirmation"]))
    assert result["result"]["released"]
    assert not (await pipe("observe"))["result"]["session"]["owned_by_requester"]
    assert "手动输入" not in "\n".join(lab[0].store.db.iterdump())
    await pipe.close()


async def test_expiry_change_and_deferred_takeover_disconnect(lab, console, monkeypatch):
    pipe = await editor(lab, console)
    with monkeypatch.context() as patch:
        patch.setattr("remote_mng.editor_channel.PAIR_SECONDS", -1)
        old = (await pipe("pair"))["result"]
        assert old["state"] == "expired" and not (await decide(console, old))["ok"]
    assert (await decide(console, (await pipe("pair"))["result"]))["ok"]
    await run(lab[0])
    state = (await pipe("observe"))["result"]["session"]
    assert (await pipe("claim", queue_args(state)))["result"]["queued"]
    await pipe.close()
    async with asyncio.timeout(2):
        while lab[0].live_session(lab[2]).deferred_claim:
            await asyncio.sleep(.01)
    assert not lab[0].live_session(lab[2]).developer_hold


async def test_reconfigured_device_blocks_paired_input(lab, console):
    pipe = await editor(lab, console)
    assert (await decide(console, (await pipe("pair"))["result"]))["ok"]
    state = (await pipe("observe"))["result"]["session"]
    # A normal edit is already blocked by the active-session guard. Simulate
    # stale terminal metadata after an external configuration change.
    lab[0].store.update(lab[2], target_config_fingerprint="a" * 64)
    assert (await pipe("input", first(state)))["error"]["code"] == "target_binding_changed"
    assert len(lab[1].writes) == 1
    await pipe.close()


@pytest.mark.parametrize("action", ["first", "input", "claim", "interrupt", "release", "resize"])
async def test_revocation_blocks_mutations_waiting_for_terminal_lock(lab, console, action):
    manager, terminal, sid, _ = lab
    pipe = await editor(lab, console)
    ticket = (await pipe("pair"))["result"]
    assert (await decide(console, ticket))["ok"]
    current = (await pipe("observe"))["result"]["session"]
    terminal.resize = AsyncMock()
    if action == "first":
        operation = pipe("input", first(current))
    elif action in {"claim", "interrupt"}:
        operation = pipe("claim", {**queue_args(current), "after_command": False, "interrupt": action == "interrupt"})
    else:
        sent = (await pipe("input", first(current)))["result"]
        if action == "input":
            operation = pipe("input", ordinary(sent, "key2", "x"))
        elif action == "resize":
            operation = pipe("resize", {"expected_control_changed_at": sent["control_changed_at"], "cols": 92, "rows": 25})
        else:
            review = (await pipe("release", handback(sent)))["result"]["review"]
            operation = pipe("release", handback(sent, confirmation=review["confirmation"]))
    session = manager.live_session(sid)
    writes = terminal.writes.copy()
    held = session.developer_hold
    async with session.lock:
        pending = asyncio.create_task(operation)
        # Confirm the original operation has reached the lock before revoking.
        async with asyncio.timeout(2):
            while not session.lock._waiters:
                await asyncio.sleep(.001)
        assert (await decide(console, ticket, "revoke"))["ok"]
    response = await pending
    assert response["error"]["code"] == "editor_unpaired"
    assert response["error"]["details"]["business_input"] == "not_sent"
    assert session.developer_hold is held
    assert terminal.writes == writes
    terminal.resize.assert_not_awaited()
    assert not (await pipe("observe"))["result"]["session"]["owned_by_requester"]
    await pipe.close()


async def test_revocation_during_resize_prevents_following_input(lab, console):
    manager, terminal, sid, _ = lab
    pipe = await editor(lab, console)
    ticket = (await pipe("pair"))["result"]
    assert (await decide(console, ticket))["ok"]
    sent = (await pipe("input", first((await pipe("observe"))["result"]["session"])))["result"]

    async def resize(*_):
        assert (await decide(console, ticket, "revoke"))["ok"]

    terminal.resize = resize
    response = await pipe("input", {**ordinary(sent, "key2", "x"), "grid": [112, 28]})
    assert response["error"]["code"] == "editor_unpaired"
    assert manager.live_session(sid).developer_hold
    assert terminal.writes[1:] == ["手动输入"]
    await pipe.close()


@pytest.mark.parametrize("failure", [False, True])
async def test_profile_opener_cannot_release_or_close_a_new_owner(lab, monkeypatch, failure):
    manager, _, _, _ = lab
    terminal = Terminal()
    monkeypatch.setattr("remote_mng.transports.open_terminal", AsyncMock(return_value=terminal))
    monkeypatch.setattr(manager.config, "profile", lambda _: {"enter": "enter", "prompt": "ready>"})
    taken = {}

    async def observe(id, *args, **kwargs):
        taken.update(await manager.session_claim(id, force=True, controller="developer:" + "a" * 32))
        if failure:
            raise RuntimeError("profile observation stopped")
        return {"matched": True}

    monkeypatch.setattr(manager, "session_wait", observe)
    opening = manager.session_open("board", profile="application", unclaimed=True)
    if failure:
        with pytest.raises(RuntimeError, match="observation stopped"):
            await opening
    else:
        result = await opening
        assert "control_token" not in result
        assert result["control_state"] == "owned"
    current = manager.live_session(taken["id"])
    assert current.developer_hold and current.token == taken["control_token"]
    assert terminal.writes == ["enter\n"]


async def test_workspace_shows_only_counts_until_review_and_filters_expiry(lab, console, monkeypatch):
    pipe = await editor(lab, console)

    async def summary():
        response = await console.get("/ui/api/overview?scope=workspace", headers=headers(console))
        result = (await response.json())["result"]["editor_access"]
        assert set(result) == {"pending", "paired", "revision"}
        return result

    assert not (await summary())["pending"]
    ticket = (await pipe("pair"))["result"]
    waiting = await summary()
    assert waiting["pending"] == 1 and not waiting["paired"]
    assert (await decide(console, ticket))["ok"]
    active = await summary()
    assert active["paired"] == 1 and not active["pending"] and active["revision"] > waiting["revision"]
    assert (await decide(console, ticket, "revoke"))["ok"]
    assert not (await summary())["paired"]
    monkeypatch.setattr("remote_mng.editor_channel.PAIR_SECONDS", -1)
    assert (await pipe("pair"))["result"]["state"] == "expired"
    index = await (await console.get(ROUTE, headers=headers(console))).json()
    assert not index["result"]["channels"]
    await pipe.close()

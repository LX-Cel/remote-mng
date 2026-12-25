"""Shared observation, durable direct input, and read-only step recovery."""
# ruff: noqa: F811 -- pytest injects the imported fixtures.
import asyncio
import json
import time

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from remote_mng.core import Manager
from remote_mng.dashboard import install_dashboard
from remote_mng.errors import RemoteError
from test_console_api import OTHER_TAB, TAB, TOKEN, headers, post, real_console, reviewed_open  # noqa: F401
from test_session_shell import enable, frame, params as shell_params, shell  # noqa: F401
from test_sessions_v02 import connected, wait_for_output  # noqa: F401
from test_transports import ssh_target  # noqa: F401


async def test_browser_direct_ssh_and_agent_share_one_pty(real_console):
    client, manager, target = real_console
    manager.config.put("lab", {**target, "cols": 98, "rows": 31})
    console = (client, manager)
    opened = (await (await post(console, "sessions/open", reviewed_open(manager, "open-both"))).json())["result"]
    sid = opened["id"]
    path = f"sessions/{sid}"
    body = {"request_id": "shared-1", "data": "shared-input\r", "expected_control_changed_at": opened["control_changed_at"]}
    denied = await post(console, path + "/input", body, tab=OTHER_TAB)
    assert (await denied.json())["error"]["details"]["business_input"] == "not_sent"
    initial = (await (await client.get("/ui/api/" + path + "/observe", headers=headers(client))).json())["result"]
    assert initial["session"]["owned_by_requester"] and TAB not in json.dumps(initial)
    assert (initial["session"]["cols"], initial["session"]["rows"], initial["session"]["protocol"]) == (98, 31, "ssh")
    sent = (await (await post(console, path + "/input", body)).json())["result"]
    assert sent["written"] and sent["outcome"] == "input_sent"
    receipt = await manager.dispatch("session.input.get", {"id": sid, "request_id": "shared-1"})
    assert receipt == sent
    assert "shared-input" not in json.dumps(receipt) and "control_token" not in receipt
    assert (await (await post(console, path + "/input", body)).json())["result"] == sent
    assert (await (await post(console, path + "/input", {**body, "data": "different"})).json())["error"]["code"] == "request_conflict"
    await wait_for_output(manager, sid, "shared-input")
    await post(console, path + "/release")
    agent = await manager.dispatch("session.claim", {"id": sid, "source": {"kind": "agent", "id": "agent-one"}})
    await manager.session_step(sid, "agent-input", agent["control_token"], "agent-1", pattern="agent-input", timeout=2)
    result = await manager.dispatch("session.observe", {"id": sid, "offset": initial["output"]["next_offset"],
                                                       "after_event": initial["next_event"]})
    events = result["events"]
    assert "shared-input" in result["output"]["data"] and "agent-input" in result["output"]["data"]
    assert [item["mode"] for item in events if item["kind"] == "input"] == ["direct", "step"]
    direct, step = [item for item in events if item["kind"] == "input"]
    assert direct["actor"]["kind"] == "console" and direct["request_id"] == "shared-1"
    assert step["actor"]["id"] == "agent-one" and step["request_id"] == "agent-1"
    assert "release" in {item["kind"] for item in events}
    assert TAB not in json.dumps(result) and agent["control_token"] not in json.dumps(result)
    previous = await client.get("/ui/api/" + path + "/inputs/shared-1", headers=headers(client, tab=OTHER_TAB))
    assert (await previous.json())["result"] == sent
    observed = (await (await client.get("/ui/api/" + path + "/observe", headers=headers(client))).json())["result"]
    assert not observed["session"]["owned_by_requester"]


async def test_direct_unknown_receipt_survives_restart_without_storing_keys(connected):
    manager, terminal, sid, _ = connected
    claim = await manager.session_claim(sid, force=True, controller="developer:" + TAB)
    data = "invisible-typed-secret\x1b[D\t"

    async def unconfirmed(value):
        assert value == data
        assert manager.collaboration.input_receipt(sid, "direct")["outcome"] == "unknown"
        raise OSError("partial write")

    terminal.on_write = unconfirmed
    params = (sid, claim["control_token"], "direct", data, claim["control_changed_at"])
    first = await manager.collaboration.direct_input(*params)
    assert first["outcome"] == "unknown" and not first["written"]
    assert await manager.collaboration.direct_input(*params) == first and terminal.writes == [data]
    assert manager.collaboration.events(sid, 0)[-1]["outcome"] == "unknown"
    assert data not in "\n".join(manager.store.db.iterdump())
    home = manager.config.home
    await manager.close()
    second = Manager(home)
    try:
        assert second.collaboration.input_receipt(sid, "direct") == first
        assert second.session_get(sid)["state"] == "disconnected"
    finally:
        await second.close()


async def test_ime_and_terminal_controls_are_delivered_verbatim_without_a_key_history(connected):
    manager, terminal, sid, token = connected
    value = "输入\t\x1b[D\x7f\r"
    await manager.session_write(sid, value, token, raw=True)
    claim = await manager.session_claim(sid, force=True, controller="developer:" + TAB)
    result = await manager.collaboration.direct_input(sid, claim["control_token"], "ime", value, claim["control_changed_at"])
    assert result["outcome"] == "input_sent" and terminal.writes == [value, value]
    assert not [item for item in manager.store.list("console_audit") if item["action"] == "session.input"]
    manager.store.update(sid, password="legacy-value", private_key="legacy-key")
    observed = await manager.session_observe(sid)
    assert "legacy-value" not in str(observed) and "legacy-key" not in str(observed)
    assert observed["output"]["data"] == "" and "输入" not in str(observed)
    inputs = [item for item in observed["events"] if item["kind"] == "input"]
    assert [e["byte_length"] for e in inputs] == [len(value.encode())] * 2
    assert all(e["mode"] == "direct" and e["cursor"] == e["next_offset"] == 0 for e in inputs)


async def test_waiters_wake_on_expiry_output_and_cancel_without_taking_control(connected):
    manager, terminal, sid, _ = connected
    claim = await manager.session_claim(sid, force=True, controller="developer:" + TAB)
    snapshot = await manager.session_observe(sid)
    session = manager.sessions[sid]
    session.control_expires_at = time.time() + 0.05
    params = {"id": sid, "after_event": snapshot["next_event"], "wait": 2}
    observers = [asyncio.create_task(manager.dispatch("session.observe", params)) for _ in range(3)]
    await asyncio.sleep(0)
    assert not manager.active_requests
    observers.pop().cancel()
    first, second = await asyncio.gather(*observers)
    assert first["session"]["control_state"] == second["session"]["control_state"] == "developer_hold"
    assert [event["kind"] for event in first["events"]] == ["expired"]
    assert first["session"]["control_changed_at"] > claim["control_changed_at"]
    pending = asyncio.create_task(manager.session_observe(sid, after_event=first["next_event"], wait=2))
    await asyncio.sleep(0)
    terminal.queue.put_nowait("output while held")
    assert (await pending)["output"]["data"] == "output while held"
    assert not terminal.writes


async def test_overview_records_expiry_at_last_durable_byte_without_reading_log(connected, monkeypatch):
    manager, terminal, sid, _ = connected
    await manager.session_claim(sid, force=True, controller="developer:" + TAB)
    terminal.queue.put_nowait("终端")
    await wait_for_output(manager, sid, "终端")
    manager.sessions[sid].control_expires_at = time.time() - 1
    with monkeypatch.context() as scoped:
        def unexpected(*args):
            pytest.fail("A summary cannot inspect terminal log files")
        scoped.setattr(manager.store, "size", unexpected)
        assert manager.session_summaries(1)[0]["control_state"] == "developer_hold"
    expired = manager.collaboration.events(sid, 0)[-1]
    assert expired["kind"] == "expired" and expired["cursor"] == len("终端".encode())


async def test_control_epoch_checked_under_lock_and_events_paginate(connected):
    manager, terminal, sid, _ = connected
    session = manager.sessions[sid]
    first = await manager.session_claim(sid, force=True, controller="developer:" + TAB)
    await session.lock.acquire()
    reclaim = asyncio.create_task(manager.session_claim(sid, force=True, controller="developer:" + TAB))
    await asyncio.sleep(0)
    pending = asyncio.create_task(manager.collaboration.direct_input(
        sid, first["control_token"], "stale", "bad", first["control_changed_at"]))
    session.lock.release()
    second = await reclaim
    with pytest.raises(RemoteError, match="Claim this session"):
        await pending
    with pytest.raises(RemoteError) as stale:
        await manager.collaboration.direct_input(sid, second["control_token"], "stale", "bad", first["control_changed_at"])
    assert stale.value.code == "control_changed" and not terminal.writes
    with pytest.raises(RemoteError) as absent:
        manager.collaboration.input_receipt(sid, "stale")
    assert absent.value.code == "not_found"
    sizes = []
    terminal.resize = lambda cols, rows: sizes.append((cols, rows))
    await manager.session_resize(sid, second["control_token"], cols=100, rows=33)
    assert sizes == [(100, 33)]
    assert (manager.session_get(sid)["cols"], manager.session_get(sid)["rows"]) == (100, 33)
    for _ in range(101):
        manager.collaboration.event(session, "resize", cols=80, rows=24)
    page = await manager.session_observe(sid)
    following = await manager.session_observe(sid, after_event=page["next_event"])
    assert len(page["events"]) == 100
    assert any(event["kind"] == "resize" and event["rows"] == 33 for event in page["events"])
    sequences = [e["sequence"] for e in page["events"] + following["events"]]
    assert sequences == sorted(set(sequences)) and len(sequences) == 105


async def test_step_observe_uses_original_criteria_and_refuses_later_input(connected):
    manager, terminal, sid, token = connected
    result = await manager.session_step(sid, "build", token, "s1", pattern="PASS", timeout=0, normalize=True)
    assert result["state"] == "unknown"
    terminal.queue.put_nowait("PA\x1b[31mSS\x1b[0m")
    await wait_for_output(manager, sid, "SS")
    human = await manager.session_claim(sid, force=True, controller="developer:" + TAB)
    matched = await manager.dispatch("session.step.observe", {"id": sid, "request_id": "s1", "timeout": 1})
    assert matched["observation"]["match"] == "PASS" and "\x1b" in matched["observation"]["data"]
    assert terminal.writes == ["build\n"] and manager.session_get(sid)["control_changed_at"] == human["control_changed_at"]
    original = await manager.session_step(sid, "next", human["control_token"], "s2", pattern="OTHER", timeout=0)
    assert original["state"] == "unknown"
    waiting = asyncio.create_task(manager.session_step_observe(sid, "s2", timeout=1))
    await asyncio.sleep(0)
    await manager.session_write(sid, "later", human["control_token"])
    terminal.queue.put_nowait("OTHER")
    recovered = await waiting
    assert recovered["reason"] == "subsequent_input" and recovered["state"] == "unknown"


async def test_delayed_browser_mutations_cannot_use_same_tabs_new_lease(real_console):
    client, manager, target = real_console
    manager.config.put("lab", target)
    console = (client, manager)
    opened = (await (await post(console, "sessions/open", reviewed_open(manager, "old-lease"))).json())["result"]
    sid, previous = opened["id"], opened["control_changed_at"]
    path = f"sessions/{sid}/"
    await post(console, path + "release", {"expected_control_changed_at": previous})
    owned = (await (await post(console, path + "claim")).json())["result"]
    epoch = owned["control_changed_at"]
    assert epoch > previous
    expiry = manager.sessions[sid].control_expires_at
    for action, params in [("release", {}), ("release", {"abandon": True}), ("resize", {"cols": 12, "rows": 12}),
                           ("heartbeat", {}), ("interrupt", {"request_id": "old-interrupt"}), ("close", {})]:
        response = await post(console, path + action, {**params, "expected_control_changed_at": previous})
        error = (await response.json())["error"]
        assert error["code"] == "control_changed" and error["details"]["business_input"] == "not_sent"
    assert manager.sessions[sid].control_expires_at == expiry
    assert manager.session_get(sid)["control_changed_at"] == epoch
    assert (await post(console, path + "heartbeat", {"expected_control_changed_at": epoch})).status == 200
    assert (await post(console, path + "release")).status == 200


async def test_browser_open_selects_existing_shared_terminal_without_taking_control(real_console):
    client, manager, target = real_console
    manager.config.put("lab", target)
    agent = await manager.session_open("lab", shared=True)
    body = {**reviewed_open(manager, "open-existing"), "shared": True}
    result = (await (await post((client, manager), "sessions/open", body)).json())["result"]
    assert result["id"] == agent["id"] and result["shared"]
    assert result["controller"] == "agent" and len(manager.sessions) == 1
    page = (await (await client.get(f"/ui/api/sessions/{agent['id']}/observe", headers=headers(client))).json())["result"]
    assert not page["session"]["owned_by_requester"]
    assert manager.sessions[agent["id"]].token == agent["control_token"]


async def test_explicit_new_shared_tab_is_distinct_and_repeat_safe(real_console):
    client, manager, target = real_console
    manager.config.put("lab", target)
    main = await manager.session_open("lab", shared=True)
    body = {**reviewed_open(manager, "new-tab"), "shared": True, "new": True}

    async def open_tab():
        response = await post((client, manager), "sessions/open", body)
        assert response.status == 200
        return (await response.json())["result"]

    first, retry = await asyncio.gather(open_tab(), open_tab())
    assert first["id"] == retry["id"] != main["id"]
    assert first["shared"] and len(manager.sessions) == 2
    assert manager.sessions[main["id"]].token == main["control_token"]
    assert (await post((client, manager), "sessions/open", {**body, "new": False})).status == 400
    ambiguous = await post((client, manager), "sessions/open",
                           {**body, "request_id": "choose-existing", "new": False})
    error = (await ambiguous.json())["error"]
    assert error["code"] == "shared_session_ambiguous"
    assert error["details"]["open_outcome"] == "not_started"
    assert set(error["details"]["session_ids"]) == {main["id"], first["id"]}
    assert len(manager.sessions) == 2


@pytest.fixture
async def command_console(shell):
    manager, _, _, _ = shell
    app = web.Application()
    install_dashboard(app, manager, TOKEN, lambda: {})
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        yield client, manager


def takeover_review(manager, sid, request_id):
    session = manager.session_get(sid)
    return {"force": True, "interrupt": True, "request_id": request_id,
            "expected_control_changed_at": session["control_changed_at"],
            "expected_input_generation": session.get("input_generation", 0),
            "expected_operation_id": session.get("shell", {}).get("active_operation")}


async def test_reviewed_interrupt_takes_over_once_and_returns_same_terminal(shell, command_console):
    manager, terminal, sid, agent_token = shell
    await enable(shell)
    command_started, interrupt_started, delivered = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def answer(data):
        if data == "\x03":
            interrupt_started.set()
            await delivered.wait()
        else:
            terminal.queue.put_nowait("Agent output\r\n")
            command_started.set()

    terminal.response = answer
    agent = asyncio.create_task(manager.session_exec(**shell_params(shell, timeout=30)))
    await asyncio.wait_for(command_started.wait(), 2)
    await wait_for_output(manager, sid, "Agent output")
    path = f"sessions/{sid}/"
    review = takeover_review(manager, sid, "interrupt-once")
    take = asyncio.create_task(post(command_console, path + "claim", review))
    await asyncio.wait_for(interrupt_started.wait(), 2)
    repeat = asyncio.create_task(post(command_console, path + "claim", review))
    pending = await asyncio.wait_for(agent, 2)
    assert pending["outcome"] == "unknown" and pending["reason"] == "interrupted"
    delivered.set()
    first, duplicate = [(await response.json())["result"] for response in await asyncio.gather(take, repeat)]
    assert first == duplicate and first["owned_by_requester"] and first["id"] == sid
    assert first["interrupt"] == {"outcome": "sent", "process_state": "unknown", "operation_id": pending["id"]}
    assert "control_token" not in first and terminal.writes.count("\x03") == 1
    with pytest.raises(RemoteError, match="Claim this session"):
        await manager.session_write(sid, "old Agent input", agent_token)
    body = {"request_id": "human-input", "data": "human input\r", "expected_control_changed_at": first["control_changed_at"]}
    assert (await post(command_console, path + "input", body)).status == 200
    epoch = {"expected_control_changed_at": first["control_changed_at"]}
    released = (await (await post(command_console, path + "release", epoch)).json())["result"]
    assert released["control_changed_at"] > first["control_changed_at"]
    returned = await manager.session_claim(sid)
    assert returned["id"] == sid and returned["cursor"] >= first["cursor"]
    stale = (await (await post(command_console, path + "claim", review)).json())["error"]
    assert stale["code"] == "control_changed" and terminal.writes.count("\x03") == 1
    assert terminal.writes[-1] == "human input\r"


async def test_reviewed_interrupt_checks_new_input_and_buffered_completion(shell, command_console):
    manager, terminal, sid, _ = shell
    await enable(shell)
    path = f"sessions/{sid}/claim"
    stale = takeover_review(manager, sid, "stale")
    pending = await manager.session_exec(**shell_params(shell, timeout=0))
    assert pending["outcome"] == "unknown"
    updated = (await (await post(command_console, path, stale)).json())["error"]
    assert updated["code"] == "foreground_changed" and updated["details"]["business_input"] == "not_sent"
    reviewed = takeover_review(manager, sid, "already-completed")
    terminal.queue.put_nowait(frame(terminal.writes[-1], "completed remotely"))
    await wait_for_output(manager, sid, "completed remotely")
    result = (await (await post(command_console, path, reviewed)).json())["error"]
    assert result["code"] == "foreground_changed"
    assert manager.session_exec_get(sid, pending["request_id"])["exit_code"] == 0
    assert manager.session_get(sid)["controller"] == "agent" and "\x03" not in terminal.writes


async def test_reviewed_interrupt_does_not_retry_uncertain_delivery(shell, command_console):
    manager, terminal, sid, token = shell
    path = f"sessions/{sid}/claim"
    stale = takeover_review(manager, sid, "stale-raw")
    await manager.session_write(sid, "still running", token, newline=True)
    changed = (await (await post(command_console, path, stale)).json())["error"]
    assert changed["code"] == "foreground_changed"

    async def lose_acknowledgement(data):
        assert data == "\x03"
        raise OSError("transport closed before confirming delivery")

    terminal.response = lose_acknowledgement
    reviewed = takeover_review(manager, sid, "lost-acknowledgement")
    first = (await (await post(command_console, path, reviewed)).json())["result"]
    assert first["owned_by_requester"]
    assert first["interrupt"] == {"outcome": "unknown", "process_state": "unknown", "operation_id": None}
    again = (await (await post(command_console, path, reviewed)).json())["result"]
    assert again == first and terminal.writes == ["still running\n", "\x03"]


async def test_browser_abort_cancels_only_its_bounded_read_on_production_runner(connected, monkeypatch):
    manager, _, sid, _ = connected
    snapshot = await manager.session_observe(sid)
    started, cancelled = asyncio.Event(), asyncio.Event()
    original = manager.session_observe

    async def tracking(*args, **kwargs):
        started.set()
        try:
            return await original(*args, **kwargs)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(manager, "session_observe", tracking)
    app = web.Application()
    install_dashboard(app, manager, TOKEN, lambda: {})
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=5, handler_cancellation=False)
    await runner.setup()
    try:
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        url = f"http://127.0.0.1:{runner.addresses[0][1]}/ui/api/sessions/{sid}/observe"
        async with ClientSession() as client:
            task = asyncio.create_task(client.get(url, params={"wait": 15, "after_event": snapshot["next_event"]},
                                                  headers={"Authorization": "Bearer " + TOKEN}))
            await asyncio.wait_for(started.wait(), 3)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await asyncio.wait_for(cancelled.wait(), 3)
        assert manager.session_get(sid)["state"] == "open" and not manager.active_requests
    finally:
        await runner.cleanup()

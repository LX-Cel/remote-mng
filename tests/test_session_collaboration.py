"""Shared observation, durable direct input, and read-only step recovery."""
# ruff: noqa: F811 -- pytest injects the imported fixtures.
import asyncio
import json
import time

from aiohttp import ClientSession, web
import pytest

from remote_mng.core import Manager
from remote_mng.dashboard import install_dashboard
from remote_mng.errors import RemoteError
from test_console_api import OTHER_TAB, TAB, TOKEN, headers, post, real_console, reviewed_open  # noqa: F401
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

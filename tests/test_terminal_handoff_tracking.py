"""Exercise delayed output, deferred console takeover and named conversation handoff."""
import asyncio
import json
from unittest.mock import AsyncMock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from remote_mng.client import Client
from remote_mng.core import Manager
from remote_mng.daemon import run as run_daemon
from remote_mng.dashboard import install_dashboard
from remote_mng.errors import RemoteError
from remote_mng.session_identity import caller_scope
from test_console_api import TAB, OTHER_TAB, TOKEN, headers
from test_console_usability_frontend import run_node
from test_session_shell import frame
from test_shared_terminal_cli import Terminal
from test_shared_terminal_return import AGENT, OTHER


@pytest.fixture
async def lab(tmp_path, monkeypatch):
    manager = Manager(tmp_path)
    manager.config.put("board", {"host": "example.invalid"})
    terminal = Terminal()
    monkeypatch.setattr("remote_mng.transports.open_terminal", AsyncMock(return_value=terminal))
    app = web.Application()
    install_dashboard(app, manager, TOKEN, lambda: {})
    try:
        async with TestClient(TestServer(app, host="127.0.0.1")) as client:
            with caller_scope(AGENT):
                shell = await manager.shared_terminal.ensure("board")
                sid = shell["id"]
                await manager.session_shell_enable(sid, shell["control_token"], confirm_posix=True)

                async def delay(data):
                    terminal.writes.append(data)

                terminal.write = delay
                yield manager, terminal, sid, client
    finally:
        await manager.close()


async def run(manager, timeout=0):
    with caller_scope(AGENT):
        return await manager.shared_terminal.run("board", "build", "r1", timeout=timeout)


async def lookup(manager, wait=0):
    with caller_scope(AGENT):
        return await manager.dispatch("session.shared.get", {"target": "board", "request_id": "r1", "wait": wait})


async def post(lab, action, params, tab=TAB):
    manager, _, sid, client = lab
    response = await client.post(f"/ui/api/sessions/{sid}/{action}", headers=headers(client, tab=tab), json=params)
    return await response.json()


async def inspect(lab, tab=TAB):
    _, _, sid, client = lab
    result = await (await client.get(f"/ui/api/sessions/{sid}/observe", headers=headers(client, tab=tab))).json()
    assert "control_token" not in json.dumps(result)
    return result["result"]["session"]


def queue_args(record, request_id="takeover", **options):
    return {"force": True, "after_command": True, "request_id": request_id,
            "expected_control_changed_at": record["control_changed_at"],
            "expected_input_generation": record["input_generation"],
            "expected_operation_id": record["shell"]["active_operation"], **options}


@pytest.mark.parametrize("code", [0, 1])
async def test_late_trailer_completes_original_without_another_run(lab, code):
    manager, terminal, sid, _ = lab
    first = await run(manager)
    assert first["state"] == "unknown" and first["tracking"]
    assert any(event.get("command_receipt", {}).get("tracking") for event in
               (await manager.session_observe(sid))["events"])
    stale = asyncio.create_task(lookup(manager, 20))
    await asyncio.sleep(0)
    stale.cancel()
    await asyncio.gather(stale, return_exceptions=True)
    assert (await lookup(manager))["tracking"]
    result = frame(terminal.writes[-1], "delayed output", code)
    terminal.output.put_nowait(result[:-3])
    assert (await lookup(manager, .03))["state"] == "unknown"
    terminal.output.put_nowait(result[-3:])
    async with asyncio.timeout(3):
        while manager.session_get(sid)["shell"].get("active_operation"):
            await asyncio.sleep(.005)
    settled = await lookup(manager)
    assert settled["id"] == first["id"] and settled["state"] == ("failed" if code else "succeeded")
    assert not settled["tracking"] and settled["exit_code"] == code
    assert settled["observation"]["data"] == "delayed output"
    assert len(terminal.writes) == 2
    assert not manager.active_requests


async def test_concurrent_agent_wait_and_retry_share_one_late_reader(lab):
    manager, terminal, _, _ = lab
    await run(manager)
    with pytest.raises(RemoteError, match="0..20"):
        await lookup(manager, 21)
    waits = [asyncio.create_task(lookup(manager, 2)), asyncio.create_task(run(manager, 2))]
    await asyncio.sleep(.01)
    terminal.output.put_nowait(frame(terminal.writes[-1]))
    first, second = await asyncio.gather(*waits)
    assert first == second
    assert first["state"] == "succeeded" and len(terminal.writes) == 2


async def test_interrupted_timeout_never_promoted_by_late_trailer(lab):
    manager, terminal, sid, _ = lab
    await run(manager)
    trailer = frame(terminal.writes[-1])
    receipt = await manager.session_interrupt(sid, manager.sessions[sid].token)
    assert receipt["written"] and terminal.writes[-1] == "\x03"
    terminal.output.put_nowait(trailer)
    await asyncio.sleep(.02)
    assert (await lookup(manager))["reason"] == "interrupted"
    assert len(terminal.writes) == 3


async def test_lost_connection_and_cancelled_wait_leave_unknown(lab):
    manager, terminal, _, _ = lab
    await run(manager)
    terminal.output.put_nowait("")
    result = await lookup(manager, 1)
    assert result["state"] == "unknown" and not result["tracking"]
    assert result["reason"] in {"connection_lost", "local_observation_stopped"}
    assert len(terminal.writes) == 2


@pytest.mark.parametrize("method", ["session.shared.get", "operation.wait", "session.observe"])
async def test_disconnect_cancels_rpc_observer_only(lab, monkeypatch, method):
    manager, terminal, sid, _ = lab
    await run(manager)
    transfer = manager.new_operation("transfer", "board")
    page = await manager.session_observe(sid)
    params = {
        "session.shared.get": {"target": "board", "request_id": "r1"},
        "operation.wait": {"id": transfer["id"]},
        "session.observe": {"id": sid, "offset": page["output"]["next_offset"], "after_event": page["next_event"]},
    }[method]
    original = manager.dispatch
    entered, cancelled = asyncio.Event(), asyncio.Event()

    async def dispatch(action, data=None):
        if action != method or (data or {}).get("wait") != 20:
            return await original(action, data)
        entered.set()
        try:
            return await original(action, data)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(manager, "dispatch", dispatch)
    monkeypatch.setattr("remote_mng.daemon.Manager", lambda _home: manager)
    client = Client(manager.config.home, autostart=False)
    client.caller = AGENT
    client.short_lived = True
    daemon = asyncio.create_task(run_daemon(manager.config.home))
    waiting = None
    try:
        async with asyncio.timeout(5):
            while not client.info():
                await asyncio.sleep(0.01)
        waiting = asyncio.create_task(client.call(method, {**params, "wait": 20}))
        await asyncio.wait_for(entered.wait(), 5)
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
        await asyncio.wait_for(cancelled.wait(), 3)
        assert not manager.operation_waiters
        assert manager.store.get(transfer["id"])["state"] == "running"
        assert (await lookup(manager))["tracking"]
        terminal.output.put_nowait(frame(terminal.writes[-1]))
        assert (await lookup(manager, 2))["state"] == "succeeded" and len(terminal.writes) == 2
        # Server shutdown must not join a long-polling client for 20 seconds.
        waiting = asyncio.create_task(client.call("operation.wait", {"id": transfer["id"]}))
        async with asyncio.timeout(5):
            while not manager.operation_waiters:
                await asyncio.sleep(0.01)
        assert (await client.call("server.stop"))["stopping"]
        await asyncio.wait_for(daemon, 5)
    finally:
        for task in (waiting, daemon):
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("late", [True, False])
async def test_queued_takeover_revokes_writer_after_exit_and_does_not_interrupt(lab, late):
    manager, terminal, sid, _ = lab
    if late:
        await run(manager)
    else:
        running = asyncio.create_task(run(manager, 3))
        async with asyncio.timeout(2):
            while len(terminal.writes) < 2:
                await asyncio.sleep(.005)
    old_token = manager.sessions[sid].token
    record = await inspect(lab)
    args = queue_args(record)
    queued = await post(lab, "claim", args)
    assert queued["result"]["queued"] and queued == await post(lab, "claim", args)
    assert (await inspect(lab))["queued_request"] == args["request_id"]
    assert "queued_request" not in await inspect(lab, OTHER_TAB)
    assert (await post(lab, "claim", args, OTHER_TAB))["error"]["code"] == "session_busy"
    assert manager.sessions[sid].token == old_token
    terminal.output.put_nowait(frame(terminal.writes[-1], "result", code=7))
    result = await lookup(manager, 2)
    if not late:
        assert result == await running
    assert result["exit_code"] == 7 and result["state"] == "failed"
    owned = await inspect(lab)
    assert owned["owned_by_requester"] and TAB not in json.dumps(owned)
    assert not (await inspect(lab, OTHER_TAB))["owned_by_requester"]
    with pytest.raises(RemoteError, match="Claim this session"):
        await manager.session_write(sid, "stale", old_token)
    with caller_scope(AGENT), pytest.raises(RemoteError) as denied:
        await manager.shared_terminal.run("board", "next", "r2")
    assert denied.value.code == "developer_control"
    assert len(terminal.writes) == 2
    await post(lab, "release", {"expected_control_changed_at": owned["control_changed_at"]})
    with caller_scope(AGENT):
        returned = await manager.shared_terminal.wait_return(sid, wait=0)
        assert returned["state"] == "ready" and not returned["handoff_summary"]["input_changed"]
        assert (await manager.shared_terminal.ensure("board", sid))["id"] == sid
    assert len(terminal.writes) == 2


async def test_takeover_cancel_and_stale_approval_cannot_steal_ownership(lab):
    manager, terminal, sid, _ = lab
    await run(manager)
    record = await inspect(lab)
    args = queue_args(record)
    assert (await post(lab, "claim", args))["result"]["queued"]
    cancel = queue_args(record, "cancel", cancel_queued="takeover")
    assert (await post(lab, "claim", cancel, OTHER_TAB))["error"]["code"] == "control_changed"
    assert not (await post(lab, "claim", cancel))["result"]["queued"]
    assert (await post(lab, "claim", args))["error"]["code"] == "control_changed"
    assert "after_command" not in (await inspect(lab))["handoff"]
    terminal.output.put_nowait(frame(terminal.writes[-1]))
    assert (await lookup(manager, 2))["exit_code"] == 0
    assert (await post(lab, "claim", queue_args(record, "stale")))["error"]["code"] == "foreground_changed"
    assert manager.sessions[sid].controller == "agent"
    assert len(terminal.writes) == 2


async def test_lost_frame_clears_reservation_and_keeps_unknown(lab, monkeypatch):
    manager, terminal, sid, _ = lab
    await run(manager)
    assert (await post(lab, "claim", queue_args(await inspect(lab))))["result"]["queued"]
    monkeypatch.setenv("RMG_MAX_LOG_BYTES", "128")
    terminal.output.put_nowait(frame(terminal.writes[-1], "x" * 500))
    receipt = await lookup(manager, 2)
    assert receipt["state"] == "unknown" and receipt["reason"] == "log_gap" and not receipt["tracking"]
    record = await inspect(lab)
    assert "after_command" not in record["handoff"] and not record["owned_by_requester"]
    assert (await post(lab, "claim", queue_args(record, "again")))["error"]["code"] == "foreground_changed"
    assert manager.sessions[sid].controller == "agent" and len(terminal.writes) == 2


async def test_changed_device_blocks_deferred_takeover(lab):
    manager, terminal, sid, _ = lab
    await run(manager)
    assert (await post(lab, "claim", queue_args(await inspect(lab))))["result"]["queued"]
    manager.config.put("board", {"host": "example.invalid", "cols": 100})
    terminal.output.put_nowait(frame(terminal.writes[-1]))
    assert (await lookup(manager, 2))["state"] == "succeeded"
    assert manager.sessions[sid].controller == "agent"
    assert "after_command" not in (await inspect(lab))["handoff"]
    with caller_scope(AGENT), pytest.raises(RemoteError) as stale:
        await manager.shared_terminal.run("board", "next", "r2", session_id=sid)
    assert stale.value.code == "session_target_changed" and len(terminal.writes) == 2


async def test_handoff_offer_expires_even_if_the_console_still_shows_it(lab):
    manager, _, sid, _ = lab
    epoch = (await inspect(lab))["control_changed_at"]
    owned = await post(lab, "claim", {"force": True, "request_id": "force", "expected_control_changed_at": epoch})
    with caller_scope(OTHER), pytest.raises(RemoteError) as exc:
        await manager.shared_terminal.ensure("board", sid)
    code = exc.value.details["handoff_code"]
    assert (await post(lab, "release", {"next_agent": code}))["error"]["code"] == "control_changed"
    manager.sessions[sid].handoff_candidates[code]["expires"] = 0
    expired = await post(lab, "release", {"next_agent": code,
                                         "expected_control_changed_at": owned["result"]["control_changed_at"]})
    assert expired["error"]["code"] == "handoff_expired"
    assert (await inspect(lab))["owned_by_requester"]


async def test_new_conversation_cannot_reuse_an_old_receipt_on_same_terminal(lab):
    manager, terminal, sid, _ = lab
    await run(manager)
    terminal.output.put_nowait(frame(terminal.writes[-1], "original result"))
    assert (await lookup(manager, 1))["state"] == "succeeded"
    with caller_scope(OTHER), pytest.raises(RemoteError) as exc:
        await manager.shared_terminal.ensure("board", sid)
    code = exc.value.details["handoff_code"]
    epoch = (await inspect(lab))["control_changed_at"]
    owned = await post(lab, "claim", {"force": True, "request_id": "force", "expected_control_changed_at": epoch})
    release = {"next_agent": code, "expected_control_changed_at": owned["result"]["control_changed_at"]}
    assert (await post(lab, "release", release))["result"]["released"]
    with caller_scope(OTHER):
        for command in ("build", "other command"):
            with pytest.raises(RemoteError) as conflict:
                await manager.shared_terminal.run("board", command, "r1")
            assert conflict.value.code == "request_conflict"
        with pytest.raises(RemoteError) as unknown:
            manager.shared_terminal.get("board", "r1")
        assert unknown.value.code == "not_found"
    assert (await lookup(manager))["observation"]["data"] == "original result"
    assert len(terminal.writes) == 2


async def test_handoff_to_new_conversation_needs_human_and_same_session(lab):
    manager, terminal, sid, _ = lab
    snapshot = await inspect(lab)
    with caller_scope(OTHER), pytest.raises(RemoteError) as denied:
        await manager.shared_terminal.ensure("board", sid)
    code = denied.value.details["handoff_code"]
    assert denied.value.code == "handoff_requested"
    assert (await inspect(lab))["handoff"]["requests"] == [code]
    with caller_scope(AGENT):
        assert (await manager.shared_terminal.ensure("board", sid))["id"] == sid
    approved = await post(lab, "claim", {"force": True, "request_id": "take",
                                        "expected_control_changed_at": snapshot["control_changed_at"]})
    epoch = approved["result"]["control_changed_at"]
    write = {"data": "sensitive bytes", "request_id": "manual", "expected_control_changed_at": epoch}
    assert (await post(lab, "input", write))["result"]["written"]
    release = {"expected_control_changed_at": epoch, "next_agent": code}
    assert (await post(lab, "release", release, OTHER_TAB))["error"]["code"] == "control_required"
    assert (await post(lab, "release", {**release, "next_agent": "deadbeef"}))["error"]["code"] == "handoff_expired"
    assert (await post(lab, "release", release))["result"]["released"]
    with caller_scope(AGENT):
        with pytest.raises(RemoteError) as previous:
            await manager.shared_terminal.ensure("board")
        assert previous.value.code == "shared_session_busy"
        with pytest.raises(RemoteError):
            await manager.session_claim(sid, force=True)
    with caller_scope(OTHER):
        received = await manager.shared_terminal.ensure("board", sid)
        assert received["id"] == sid
        assert received["handoff_summary"]["input_changed"]
        assert "sensitive bytes" not in json.dumps(received["handoff_summary"])
    assert len(terminal.writes) == 2


def test_console_queue_then_cancel_and_explicit_handoff():
    run_node(r"""
(async()=>{
 let record={id:'sh',target:'lab',state:'open',shared:true,controller:'agent',
   controller_source:{kind:'agent'},created_by:{kind:'agent'},control_state:'owned',control_changed_at:107,
   input_generation:11,shell:{state:'busy',active_operation:'build'},handoff:{state:'idle'}};
 let pending;
 dashboard.confirm=async()=>true;
 customApi=(path,method,params)=>{
   if(observes(path,'sh'))return observation(record);
   if(path==='sessions/sh/claim'){
     assert(params.after_command);assert(!params.interrupt);assert.equal(params.expected_operation_id,'build');
     if (!params.cancel_queued) {
        pending=params.request_id;
        record.handoff.after_command='build';record.queued_request=pending;
        return {queued:true};
     }
     assert.equal(params.cancel_queued,pending);
     delete record.handoff.after_command;delete record.queued_request;
     return {queued:false};
   }
   if(path==='sessions/sh/release'){
     assert.equal(params.next_agent,'aabbccdd');record.owned_by_requester=false;
     return {released:true};
   }
 };
 load();await flush();const select=()=>document.emit('rmg:select-session',{id:'sh'});
 await select();const button=$('session-claim-after');
 assert(!button.hidden);await button.click();await flush();
 assert(pending);assert.equal(button.textContent,'取消预约');
 await button.click();await flush();assert.equal(button.textContent,'本条结束后接管');
 record={...record,controller:'human',shell:{},owned_by_requester:true,handoff:{requests:['aabbccdd']}};
 await select();const choices=$('session-handoff-requests');
 assert(!choices.hidden && choices.children.length===1);await choices.children[0].click();await flush();
 assert.equal(calls.filter(c=>c.path.endsWith('/release')).length,1);
})().catch(e=>{console.error(e);process.exitCode=1});
""")

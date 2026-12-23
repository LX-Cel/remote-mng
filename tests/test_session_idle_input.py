"""A real console over a controlled PTY. No unrequested remote input is permitted."""
# ruff: noqa: F811 -- pytest injects the imported fixture.
import asyncio
import json
import os
import shutil
from unittest.mock import AsyncMock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from remote_mng.core import Manager
from remote_mng.dashboard import install_dashboard
from remote_mng.errors import RemoteError
from remote_mng.session_identity import caller_scope
from remote_mng.session_readiness import InputState, manual_input
from test_console_api import OTHER_TAB, TAB, TOKEN, post as console_post, reviewed_open
from test_shared_terminal_cli import Terminal
from test_session_shell import PosixTerminal, frame
from test_shared_terminal_return import AGENT, OTHER, wait_return
from test_terminal_handoff_tracking import inspect, lab, post, queue_args, run  # noqa: F401


def first(state, data="手动输入", request_id="first"):
    return {"claim_if_idle": True, "request_id": request_id, "data": data,
            "expected_input_generation": state["input_generation"], "expected_cursor": state["cursor"],
            "expected_control_changed_at": state["control_changed_at"]}


def ordinary(receipt, request_id, data):
    return {"expected_control_changed_at": receipt["control_changed_at"], "request_id": request_id, "data": data}


def handback(receipt, **changes):
    return {"expected_control_changed_at": receipt["control_changed_at"], "smart": True, **changes}


async def output(lab, data):
    manager, terminal, sid, _ = lab
    before = manager.store.size(sid)
    terminal.output.put_nowait(data)
    async with asyncio.timeout(3):
        while manager.store.size(sid) == before:
            await asyncio.sleep(.005)


async def test_first_real_input_grants_and_sends_once_under_one_lease(lab):
    manager, terminal, sid, _ = lab
    agent = manager.live_session(sid).token
    initial = await inspect(lab)
    assert initial["idle_claimable"] and not initial["owned_by_requester"]
    body = first(initial)
    responses = await asyncio.gather(*(post(lab, "input", body) for _ in range(2)))
    assert responses[0] == responses[1] and responses[0]["ok"], responses
    sent = responses[0]["result"]
    assert sent["claimed"] and sent["outcome"] == "input_sent"
    assert sent["control_changed_at"] > initial["control_changed_at"]
    assert "control_token" not in sent and TAB not in str(sent)
    assert (await inspect(lab))["owned_by_requester"] and not (await inspect(lab, OTHER_TAB))["idle_claimable"]
    assert manager.collaboration.input_receipt(sid, "first") == sent
    for tab, params in ((OTHER_TAB, body), (TAB, {**body, "data": "new"})):
        rejected = await post(lab, "input", params, tab)
        assert rejected["error"]["details"]["business_input"] == "not_sent"
    with pytest.raises(RemoteError, match="Claim this session"):
        await manager.session_write(sid, "stale agent", agent)
    assert (await post(lab, "input", ordinary(sent, "follow", "2")))["ok"]
    assert terminal.writes[1:] == [body["data"], "2"]
    assert body["data"] not in "\n".join(manager.store.db.iterdump())


@pytest.mark.parametrize("shell", ["bash", "dash", "busybox"])
async def test_real_pty_agent_resumes_human_environment(tmp_path, monkeypatch, shell):
    binary = shutil.which(shell)
    if os.name == "nt" or not binary:
        pytest.skip(f"Requires a Linux PTY and {shell}")
    arguments = {"bash": ["--noprofile", "--norc"], "dash": [], "busybox": ["ash"]}
    manager = Manager(tmp_path / "state")
    manager.config.put("board", {"host": "example.invalid"})
    terminal = PosixTerminal([binary, *arguments[shell]])
    connect = AsyncMock(return_value=terminal)
    monkeypatch.setattr("remote_mng.transports.open_terminal", connect)
    app = web.Application()
    install_dashboard(app, manager, TOKEN, lambda: {})
    try:
        async with TestClient(TestServer(app, host="127.0.0.1")) as client:
            with caller_scope(AGENT):
                start = await manager.shared_terminal.run(
                    "board", "PS1='dev@board:~$ '; export RMG_FROM_AGENT=agent", "start",
                    confirm_posix=True, timeout=4)
                sid = start["session_id"]
                assert start["exit_code"] == 0
                room = manager, terminal, sid, client

                def at_prompt(offset=0):
                    data = manager.session_read(sid, offset=offset)["data"]
                    return data.removesuffix("\x1b[6n").rstrip().endswith("dev@board:~$")

                async with asyncio.timeout(5):
                    while not at_prompt() or not (state := await inspect(room))["idle_claimable"]:
                        await asyncio.sleep(.01)
                human = (await post(room, "input", first(state, "cd / && export RMG_FROM_HUMAN=human")))["result"]
                review = (await post(room, "release", handback(human)))["result"]
                assert review["review"]["pending_input"] and not review["released"]
                previous = manager.store.size(sid)
                assert (await post(room, "input", ordinary(human, "enter", "\r")))["ok"]
                async with asyncio.timeout(5):
                    while not at_prompt(previous):
                        await asyncio.sleep(.01)
                release = (await post(room, "release", handback(human)))["result"]
                assert release["released"] and "review" not in release
                result = await manager.shared_terminal.run(
                    "board", 'test "$PWD|$RMG_FROM_AGENT|$RMG_FROM_HUMAN" = "/|agent|human"', "continue",
                    session_id=sid, confirm_posix=True, timeout=4)
                assert result["exit_code"] == 0 and result["session_id"] == sid
                connect.assert_awaited_once()
    finally:
        await manager.close()
        await terminal.close()


async def test_two_tabs_only_winner_sends_and_expiry_or_abandonment_is_not_idle(lab):
    manager, terminal, sid, _ = lab
    state = await inspect(lab)
    tabs = (TAB, OTHER_TAB)
    responses = await asyncio.gather(*(post(lab, "input", first(state, str(i), f"id-{i}"), tab)
                                       for i, tab in enumerate(tabs)))
    assert sum(r["ok"] for r in responses) == 1
    winner = next(i for i, r in enumerate(responses) if r["ok"])
    assert terminal.writes[1:] == [str(winner)]
    manager.live_session(sid).control_expires_at = 0
    for phase in ("expired", "abandoned"):
        state = await inspect(lab)
        assert not state["idle_claimable"] and state["control_state"] == "developer_hold"
        assert not (await post(lab, "input", first(state, request_id=phase)))["ok"]
        if phase == "expired":
            assert (await post(lab, "claim", {}))["ok"]
            assert (await post(lab, "release", {"abandon": True}))["result"]["released"]
    assert terminal.writes[1:] == [str(winner)]


@pytest.mark.parametrize("data", ["\x1b[I", "\x1b[O", "\x1b[12;45R", "\x1b[?1;2c", "\x1b[<0;2;1M",
                                  "\x1b]10;rgb:ff/ff/ff\x07", "\x03", "\x04", "\x1a", "\x00", ""])
def test_automatic_reports_and_signals_are_not_manual_input(data):
    assert not manual_input(data)


@pytest.mark.parametrize("data", ["A", "输入", "\x1bOA", "\x1b[B", "\x1b[200~" + "字" * 2042, "\x1b[200~a\nb\x1b[201~"])
def test_manual_input_including_split_paste_and_ss3(data):
    assert manual_input(data)


async def test_idle_claim_rechecks_input_output_and_target_before_changing_epoch(lab):
    manager, terminal, sid, _ = lab
    state = await inspect(lab)
    body = first(state)
    for fields in ({"expected_input_generation": False}, {"expected_cursor": None},
                   {"expected_input_generation": state["input_generation"] + 1}, {"data": "\x1b[I"}):
        reply = await post(lab, "input", {**body, **fields})
        assert reply["error"]["details"]["business_input"] == "not_sent"
    async with manager.live_session(sid).lock:
        queued = asyncio.create_task(post(lab, "input", body))
        await asyncio.sleep(.01)
        await output(lab, "\r\nuser@board:~$ ")
    assert (await queued)["error"]["code"] == "foreground_changed"
    fresh = await inspect(lab)
    # Model an open session whose recorded configuration predates the current one.
    manager.store.update(sid, target_config_fingerprint="a" * 64)
    rejected = await post(lab, "input", first(fresh))
    assert rejected["error"]["details"]["business_input"] == "not_sent"
    assert manager.store.get(sid)["control_changed_at"] == state["control_changed_at"]
    assert len(terminal.writes) == 1


async def test_busy_reservation_and_deferred_claim_cannot_be_overridden(lab):
    manager, terminal, sid, _ = lab
    session = manager.live_session(sid)
    initial = await inspect(lab)
    async with manager.shared_terminal.locked_target("board"):
        assert not (await inspect(lab))["idle_claimable"]
        assert not (await post(lab, "input", first(initial)))["ok"]
    active = await run(manager)
    busy = await inspect(lab)
    assert not busy["idle_claimable"] and active["tracking"]
    assert (await post(lab, "claim", queue_args(busy), OTHER_TAB))["result"]["queued"]
    for state in (initial, busy, await inspect(lab)):
        assert (await post(lab, "input", first(state)))["error"]["details"]["business_input"] == "not_sent"
    assert session.deferred_claim and len(terminal.writes) == 2
    await output(lab, frame(terminal.writes[-1]))
    async with asyncio.timeout(3):
        while not (await inspect(lab, OTHER_TAB))["owned_by_requester"]:
            await asyncio.sleep(.005)
    assert len(terminal.writes) == 2


async def test_smart_return_keeps_waiting_agent_and_rechecks_input_and_output(lab):
    manager, terminal, sid, _ = lab
    sent = (await post(lab, "input", first(await inspect(lab), "unsent-private")))["result"]
    waiting = asyncio.create_task(wait_return(manager, sid))
    try:
        await asyncio.sleep(0)
        params = handback(sent)
        response = (await post(lab, "release", params))["result"]
        assert not response["released"] and response["review"]["reason"] == "pending_input"
        assert response["review"]["waiting"] and not waiting.done()
        assert "unsent-private" not in json.dumps(response) and (await inspect(lab))["owned_by_requester"]
        code = response["review"]["confirmation"]
        await post(lab, "input", ordinary(sent, "more", "x"))
        stale = (await post(lab, "release", {**params, "confirmation": code}))["result"]
        assert not stale["released"] and stale["review"]["changed"]
        await output(lab, "\r\nbackground")
        stale = (await post(lab, "release", {**params, "confirmation": stale["review"]["confirmation"]}))["result"]
        assert not stale["released"] and stale["review"]["changed"] and not waiting.done()
        finished = await post(lab, "release", {**params, "confirmation": stale["review"]["confirmation"]})
        assert finished["result"]["released"] and finished["result"]["handoff"]["state"] == "returned"
        resumed = await asyncio.wait_for(waiting, 2)
        assert resumed["state"] == "ready"
        summary = resumed["handoff_summary"]
        assert summary == finished["result"]["handoff_summary"] == manager.session_get(sid)["handoff_summary"]
        assert summary["pending_input"] is True and summary["review_reason"] == "pending_input"
        assert summary["foreground"] == "unknown" and "confirmation" not in summary
        assert "unsent-private" not in json.dumps(summary)
        with caller_scope(AGENT):
            for confirmed in (False, True):
                with pytest.raises(RemoteError) as blocked:
                    await manager.shared_terminal.run("board", "pwd", "next", confirm_posix=confirmed)
                assert blocked.value.code == "shell_not_ready"
                assert blocked.value.details["business_input"] == "not_sent"
                assert blocked.value.details["pending_input"] is True
            with pytest.raises(RemoteError, match="clear any input"):
                await manager.session_shell_enable(sid, manager.live_session(sid).token, confirm_posix=True)
        assert terminal.writes[1:] == ["unsent-private", "x"]
    finally:
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)


async def test_review_cannot_change_destination_or_survive_a_new_lease(lab):
    manager, terminal, sid, _ = lab
    human = (await post(lab, "input", first(await inspect(lab))))["result"]
    code = manager.shared_terminal.offer(manager.live_session(sid), OTHER["id"])
    params = handback(human)
    preview = (await post(lab, "release", params))["result"]["review"]
    changed = await post(lab, "release", {**params, "confirmation": preview["confirmation"], "next_agent": code})
    assert changed["result"]["review"]["changed"]
    assert manager.shared_terminal.owners[manager.live_session(sid)] != OTHER["id"]
    replacement = (await post(lab, "claim", {"force": True}))["result"]
    assert not (await post(lab, "release", {**params, "confirmation": preview["confirmation"]}))["ok"]
    renewed = await post(lab, "release", handback(replacement, confirmation=preview["confirmation"]))
    assert not renewed["result"]["released"] and renewed["result"]["review"]["changed"]
    assert len(terminal.writes) == 2


async def test_smart_return_observes_true_foreground_without_probing_or_interrupting(lab):
    manager, terminal, _, _ = lab
    active = await run(manager)
    human = (await post(lab, "claim", {"force": True}))["result"]
    params = handback(human)
    response = (await post(lab, "release", params))["result"]
    assert not response["released"] and response["review"]["reason"] == "foreground"
    assert response["review"]["operation_id"] == active["id"] and len(terminal.writes) == 2
    done = await post(lab, "release", {**params, "confirmation": response["review"]["confirmation"]})
    assert done["result"]["released"] and len(terminal.writes) == 2
    assert done["result"]["handoff_summary"]["foreground"] == "shell_command"
    assert done["result"]["handoff_summary"]["pending_operation"] == active["id"]
    assert not (await inspect(lab))["idle_claimable"]


async def test_partial_write_is_never_replayed_or_assumed_idle(lab):
    _, terminal, _, _ = lab

    async def fail(data):
        terminal.writes.append(data)
        raise OSError("simulated partial write")

    terminal.write = fail
    body = first(await inspect(lab), "command\r")
    first_result = (await post(lab, "input", body))["result"]
    assert first_result["outcome"] == "unknown"
    assert (await post(lab, "input", body))["result"] == first_result
    await output(lab, "\r\nuser@board:~$ ")
    pending = (await post(lab, "release", handback(first_result)))["result"]
    assert pending["review"]["reason"] == "uncertain" and terminal.writes[1:] == ["command\r"]


@pytest.mark.parametrize(("tail", "reason", "foreground"), [
    ("\r\n\x1b[32muser@board:~$ \x1b[0m", None, None),
    ("\r\nuser@board:~$ \x1b[6n", None, None),
    ("\r\nPassword: \x1b[6n", "foreground", "login"),
    ("\r\n# ", None, None), ("\r\nLoading 55%", "uncertain", "unknown"),
    ("\r\nCost: 12$", "uncertain", "unknown"),
    ("\r\nPassword: ", "foreground", "login"), ("\r\nTI> ", "foreground", "application"),
    ("\r\niBMC:/> ", "foreground", "management_cli"),
    ("\r\n\x1b[?1049hready# ", "foreground", "alternate_screen"),
])
async def test_return_after_enter_needs_fresh_evidence(lab, tail, reason, foreground):
    _, terminal, _, _ = lab
    sent = (await post(lab, "input", first(await inspect(lab), "launch\r")))["result"]
    early = (await post(lab, "release", handback(sent)))["result"]
    assert not early["released"] and early["review"]["reason"] == "uncertain"
    await output(lab, tail)
    stale = await post(lab, "release", handback(sent, confirmation=early["review"]["confirmation"]))
    assert not stale["result"]["released"] and stale["result"]["review"]["changed"]
    fresh = (await post(lab, "release", handback(sent)))["result"]
    if reason is None:
        assert fresh["released"]
    else:
        assert fresh["review"]["reason"] == reason and fresh["review"]["foreground"] == foreground
    assert terminal.writes[1:] == ["launch\r"]


@pytest.mark.parametrize("key", ["\x03", "\x15"])
async def test_cancel_or_clear_only_looks_idle_after_a_new_prompt(lab, key):
    _, terminal, _, _ = lab
    sent = (await post(lab, "input", first(await inspect(lab))))["result"]
    await post(lab, "input", ordinary(sent, "clear", key))
    response = (await post(lab, "release", handback(sent)))["result"]
    assert response["review"]["reason"] == "uncertain"
    await output(lab, "\r\n/ # ")
    assert (await post(lab, "release", handback(sent)))["result"]["released"]
    assert terminal.writes[1:] == ["手动输入", key]


async def test_bracketed_paste_stays_pending_until_enter_even_with_multiline_data(lab):
    sent = (await post(lab, "input", first(await inspect(lab), "\x1b[200~a\n")))["result"]
    for index, fragment in enumerate(("b\n\x1b[20", "1~", "")):
        if fragment:
            assert (await post(lab, "input", ordinary(sent, f"paste{index}", fragment)))["ok"]
        result = (await post(lab, "release", handback(sent)))["result"]
        assert not result["released"] and result["review"]["pending_input"]
    await post(lab, "input", ordinary(sent, "submit", "\r"))
    await output(lab, "\r\nuser@board:/tmp$ ")
    assert (await post(lab, "release", handback(sent)))["result"]["released"]


async def test_stale_ready_frame_never_trumps_a_dialog_or_split_alternate_screen(lab):
    manager, terminal, sid, _ = lab
    for data in ("Proceed [y/N]? ", "\x1eRMG:" + "0" * 32 + ":READY:hi:0:1\x1f", "\x1b[?10", "49h\r\n# "):
        await output(lab, data)
        current = await inspect(lab)
        assert current["shell"]["state"] == "ready" and not current["idle_claimable"]
        assert not (await post(lab, "input", first(current)))["ok"]
    human = (await post(lab, "claim", {"force": True}))["result"]
    assert (await post(lab, "release", handback(human)))["result"]["review"]["foreground"] == "alternate_screen"
    await output(lab, "\x1b[?1049l\r\n# ")
    assert (await post(lab, "release", handback(human)))["result"]["released"]
    assert not manager.live_session(sid).token and len(terminal.writes) == 1


@pytest.mark.parametrize("sequence", ["\x1b[?1049;25h", "\x1b[?25;1049h", "\x9b?1049h",
                                      "\x9b?25;47;7h", "\x1b[?25;1047;7h"])
async def test_combined_alternate_modes_reject_first_key_and_require_handback_review(lab, sequence):
    _, terminal, _, _ = lab
    await output(lab, sequence[:2])
    await output(lab, sequence[2:] + "\r\n# ")
    current = await inspect(lab)
    assert not current["idle_claimable"] and not (await post(lab, "input", first(current)))["ok"]
    human = (await post(lab, "claim", {"force": True}))["result"]
    review = (await post(lab, "release", handback(human)))["result"]["review"]
    assert review["foreground"] == "alternate_screen" and not review["pending_input"]
    await output(lab, sequence[:-1] + "l\r\n# ")
    assert (await post(lab, "release", handback(human)))["result"]["released"]
    assert len(terminal.writes) == 1


def test_split_mode_parser_retains_only_known_state_and_handles_every_boundary():
    state = InputState()
    private = "987654321" * 100
    state.output("\x1b[?" + private)
    assert private not in repr(vars(state)) and state.screen_prefix
    state.output("h")
    assert not state.alternate and not state.screen_prefix
    for code in "\x1b[?25;01049;7h":
        state.output(code)
    assert state.alternate
    state.output("\x1b[?10490l\x1b[?25l")
    assert state.alternate
    for code in "\x9b?7;1049l":
        state.output(code)
    assert not state.alternate and not state.screen_prefix


async def test_unclaimed_terminal_and_explicit_cli_return_preserve_original_behavior(lab):
    manager, terminal, sid, _ = lab
    session = manager.live_session(sid)
    # Explicit CLI release retains the one-call contract and never returns a
    # browser confirmation. An unclaimed, idle terminal can take the first key.
    released = await manager.dispatch("session.release", {"id": sid, "control_token": session.token})
    assert released["released"] and "review" not in released
    state = await inspect(lab)
    assert state["idle_claimable"]
    assert (await post(lab, "input", first(state)))["result"]["claimed"]
    assert (await post(lab, "release", {}))["result"]["released"]
    assert not (await inspect(lab))["idle_claimable"] and terminal.writes[1:] == ["手动输入"]


async def test_pending_conversation_and_cli_control_need_explicit_takeover(lab):
    manager, terminal, sid, _ = lab
    session = manager.live_session(sid)
    manager.shared_terminal.offer(session, OTHER["id"])
    state = await inspect(lab)
    assert not state["idle_claimable"] and not (await post(lab, "input", first(state)))["ok"]
    session.handoff_candidates.clear()
    session.controller_source = {"kind": "cli", "id": "human-cli"}
    assert not (await inspect(lab))["idle_claimable"]
    assert not (await post(lab, "input", first(state)))["ok"] and len(terminal.writes) == 1


async def test_release_with_no_changes_returns_immediately_and_never_probes(lab):
    _, terminal, _, _ = lab
    human = (await post(lab, "claim", {"force": True}))["result"]
    result = (await post(lab, "release", handback(human)))["result"]
    assert result["released"] and "review" not in result and len(terminal.writes) == 1
    assert {"review_reason", "foreground", "pending_input"}.isdisjoint(result["handoff_summary"])


async def test_smart_return_rejects_missing_epoch_or_improper_options(lab):
    human = (await post(lab, "claim", {"force": True}))["result"]
    for body in ({"smart": True}, {"confirmation": "a" * 64}, handback(human, confirmation="x"),
                 handback(human, smart="yes"), handback(human, abandon=True)):
        assert not (await post(lab, "release", body))["ok"]
        assert (await inspect(lab))["owned_by_requester"]


@pytest.mark.parametrize(("protocol", "prompt"), [
    ("ssh", "\x1b[?2004huser@lab:~$ "), ("telnet", "\r\n/ # "),
])
async def test_console_opened_idle_shell_can_return_without_a_probe(lab, monkeypatch, protocol, prompt):
    from unittest.mock import AsyncMock

    manager, _, _, client = lab
    terminal = Terminal()
    terminal.initial_output = prompt
    monkeypatch.setattr("remote_mng.transports.open_terminal", AsyncMock(return_value=terminal))
    manager.config.put("lab", {"host": "example.invalid", "protocol": protocol, "shell": "posix"})
    params = {**reviewed_open(manager, "manual-open"), "shared": True}
    response = await console_post((client, manager), "sessions/open", params)
    opened = (await response.json())["result"]
    manual = manager, terminal, opened["id"], client
    human = await inspect(manual)
    assert human["owned_by_requester"] and human["input_generation"] == 0
    result = (await post(manual, "release", handback(human)))["result"]
    assert result["released"] and terminal.writes == []
    available = await inspect(manual)
    assert available["idle_claimable"] and not available["owned_by_requester"]
    assert (await post(manual, "input", first(available)))["result"]["claimed"]
    assert terminal.writes == ["手动输入"]


async def test_review_never_echoes_sensitive_input_or_accepts_replaced_code(lab):
    manager, _, sid, _ = lab
    await post(lab, "claim", {"force": True})
    secret = "invisible-handback-value"
    await manager.session_write(sid, secret, manager.live_session(sid).token, sensitive=True)
    params = handback(await inspect(lab))
    first_review = (await post(lab, "release", params))["result"]["review"]
    second_review = (await post(lab, "release", params))["result"]["review"]
    assert first_review["confirmation"] != second_review["confirmation"]
    refused = await post(lab, "release", {**params, "confirmation": first_review["confirmation"]})
    assert not refused["result"]["released"] and (await inspect(lab))["owned_by_requester"]
    assert secret not in json.dumps([first_review, second_review, refused])
    assert secret not in "\n".join(manager.store.db.iterdump())


@pytest.mark.parametrize(("dialog", "foreground"), [
    ("\r\nPassword: ", "login"), ("\r\niBMC:/> ", "management_cli"), ("\x1b[?1049h\r\n# ", "alternate_screen"),
])
async def test_risky_return_blocks_stale_ready_until_fresh_prompt(lab, dialog, foreground):
    manager, terminal, sid, _ = lab
    human = (await post(lab, "claim", {"force": True}))["result"]
    await output(lab, dialog)
    review = (await post(lab, "release", handback(human)))["result"]["review"]
    done = await post(lab, "release", handback(human, confirmation=review["confirmation"]))
    assert done["result"]["handoff_summary"]["foreground"] == foreground
    assert manager.session_get(sid)["shell"]["state"] == "ready"
    with caller_scope(AGENT):
        for confirmed in (False, True):
            with pytest.raises(RemoteError) as blocked:
                await manager.shared_terminal.run("board", "pwd", "after", confirm_posix=confirmed)
            assert blocked.value.details["foreground"] == foreground
        token = manager.live_session(sid).token
        denied = await manager.session_exec(sid, "pwd", token, "raw", timeout=0)
        assert denied["outcome"] == "not_sent" and denied["error"]["code"] == "shell_not_ready"
        with pytest.raises(RemoteError) as unprepared:
            await manager.session_prepare(sid, ["mdbctl"], token, "check", timeout=0)
        assert unprepared.value.details["business_input"] == "not_sent"
        assert len(terminal.writes) == 1
        await output(lab, "\x1b[?1049l\r\nlab@board:~$ ")
        terminal.write = Terminal.write.__get__(terminal)
        result = await manager.shared_terminal.run("board", "pwd", "after")
    assert result["state"] == "succeeded" and len(terminal.writes) == 2


async def test_return_to_custom_prompt_requires_explicit_shell_confirmation(lab):
    manager, terminal, _, _ = lab
    human = (await post(lab, "claim", {"force": True}))["result"]
    await output(lab, "\r\nfixture> ")
    review = (await post(lab, "release", handback(human)))["result"]["review"]
    done = await post(lab, "release", handback(human, confirmation=review["confirmation"]))
    assert done["result"]["released"]
    with caller_scope(AGENT):
        with pytest.raises(RemoteError) as blocked:
            await manager.shared_terminal.run("board", "pwd", "check")
        assert blocked.value.details["business_input"] == "not_sent" and len(terminal.writes) == 1
        terminal.write = Terminal.write.__get__(terminal)
        result = await manager.shared_terminal.run("board", "pwd", "check", confirm_posix=True)
    assert result["state"] == "succeeded" and len(terminal.writes) == 3


async def test_safe_handoff_rechecks_late_output_under_shell_lock(lab):
    manager, terminal, sid, _ = lab
    human = (await post(lab, "claim", {"force": True}))["result"]
    assert (await post(lab, "release", handback(human)))["result"]["released"]
    with caller_scope(AGENT):
        token = (await manager.shared_terminal.ensure("board"))["control_token"]
        async with manager.live_session(sid).lock:
            sent = asyncio.create_task(manager.session_exec(sid, "pwd", token, "racing", timeout=0))
            async with asyncio.timeout(2):
                while not manager.shell_commands.waiters:
                    await asyncio.sleep(0)
            await output(lab, "\r\nPassword: ")
        result = await sent
    assert result["outcome"] == "not_sent" and result["error"]["details"]["foreground"] == "login"
    assert len(terminal.writes) == 1

"""Tool preparation is scoped to an authorized, still-connected shell."""
# ruff: noqa: F811 -- pytest imports the real and simulated terminal fixtures by name.
import asyncio
import re
import shlex
import shutil
import sqlite3

import pytest

from remote_mng.errors import RemoteError
from remote_mng.core import Manager
from remote_mng.target_environment import inspection_id, set_environment
from test_session_shell import enable, frame, real_shell, shell  # noqa: F401


def hi1712(manager):
    binding = manager.target_check_binding("board")
    set_environment(manager, "board", "hi1712-openubmc", binding["target_generation"],
                    binding["target_config_fingerprint"])


def request(context, rid="tools", names=None, timeout=0.5):
    manager, _, sid, token = context
    return manager.session_prepare(sid, names or ["mdbctl", "ipmitool"], token, rid, timeout=timeout)


class ProbeResponses:
    def __init__(self, context, *, ipmi=True, mdb=False, installed=True):
        self.terminal = context[1]
        self.terminal.response = self.answer
        self.ipmi = ipmi
        self.mdb = mdb
        self.installed = installed
        self.loads = 0
        self.hold_load = False
        self.load_frame = None
        self.hold = asyncio.Event()
        self.help = "Usage: help [command]\nGet all command help information.\nUsage: lsmc\n"
        self.flags = "hi"
        self.unreadable = False
        self.partial_load = False

    async def answer(self, wire):
        m = re.search(r"'RMG:([a-f0-9]+):'", wire)
        marker = "RMG_TOOL_" + m[1]
        if ". /etc/profile" in wire:
            self.loads += 1
            self.mdb = self.installed and not self.unreadable
            if self.partial_load:
                self.ipmi = False
            out = frame(wire, marker + (":unreadable\n" if self.unreadable else ":readable\n"),
                        code=int(self.unreadable or self.partial_load), flags=self.flags)
            self.hold.set()
            if self.hold_load:
                self.load_frame = out
                return
        elif "command -v mdbctl" in wire:
            out = frame(wire, marker + (":alias\n" + self.help if self.mdb else ":unresolved\n"),
                        code=0 if self.mdb else 1)
        elif "command -v ipmitool" in wire:
            out = frame(wire, marker + (":command\nipmitool version 1.8.19\n" if self.ipmi else ":unresolved\n"),
                        code=0 if self.ipmi else 1)
        else:
            out = frame(wire, "ok")
        self.terminal.queue.put_nowait(out)


async def test_alias_load_partial_success_and_conditional_same_shell_dispatch(shell):
    manager, terminal, sid, token = shell
    hi1712(manager)
    await enable(shell)
    probes = ProbeResponses(shell, ipmi=False)
    result = await request(shell)
    assert result["current"] and result["profile_load"] == "loaded_this_session"
    assert result["state"] == "partial" and probes.loads == 1
    assert result["tools"]["ipmitool"]["reason"] == "not_found_after_profile"
    mdb = result["tools"]["mdbctl"]
    assert (mdb["before"], mdb["after"], mdb["startup"]) == ("unresolved", "alias", "verified")
    assert manager.session_get(sid)["last_prepare_request_id"] == "tools"
    assert manager.session_prepare_get(sid, "tools") == result
    assert "frame" not in result and token not in str(result)
    action = mdb["next_action"]
    denied = await manager.session_exec(sid, "false", token, "no", prepared_request_id="tools", prepared_tool="ipmitool")
    assert denied["error"]["code"] == "tool_preparation_required" and not denied["written"]
    params = {**action["params"], "command": "mdbctl help", "control_token": token, "request_id": "business"}
    cmd = await manager.dispatch(action["method"], params)
    assert cmd["state"] == "succeeded"
    assert not manager.session_prepare_get(sid, "tools")["current"]
    assert await manager.dispatch(action["method"], params) == cmd
    stale = await manager.dispatch(action["method"], {**params, "request_id": "different"})
    assert stale["error"]["code"] == "tool_preparation_required" and not stale["written"]
    assert len(terminal.writes) == 7


async def test_existing_tools_required_profile_and_bad_help_are_independent(shell):
    manager, _, sid, token = shell
    with pytest.raises(RemoteError) as error:
        await request(shell)
    assert error.value.code == "shell_not_ready"
    await enable(shell)
    hi1712(manager)
    probes = ProbeResponses(shell, mdb=True)
    both = await request(shell)
    assert both["state"] == "succeeded" and both["profile_load"] == "not_needed" and probes.loads == 0
    probes.help = "Failed: invalid input parameter.\nUsage: lsmc\nUsage: help"
    false_help = await request(shell, "second", ["mdbctl"])
    assert false_help["tools"]["mdbctl"]["startup"] == "failed"
    probes.help = "an unfamiliar CLP prompt"
    unknown = await request(shell, "third", ["mdbctl"])
    assert unknown["tools"]["mdbctl"]["reason"] == "unrecognized_output" and probes.loads == 0
    with pytest.raises(RemoteError, match="different set"):
        await manager.session_prepare(sid, ["ipmitool"], token, "third")
    with pytest.raises(RemoteError) as denied:
        await manager.session_prepare(sid, ["unknown"], token, "new")
    assert denied.value.code == "invalid_tools"


async def test_missing_profile_and_reconfigured_target_do_not_dispatch(shell):
    manager, terminal, sid, token = shell
    await enable(shell)
    probes = ProbeResponses(shell)
    generic = await request(shell)
    assert generic["profile_load"] == "not_applicable" and probes.loads == 0
    hi1712(manager)
    assert not manager.session_prepare_get(sid, "tools")["current"]
    probes.unreadable = True
    unavailable = await request(shell, "hi1712")
    assert unavailable["profile_load"] == "unreadable" and probes.loads == 1
    count = len(terminal.writes)
    with manager.config.lock:
        config = manager.config.read()
        config["targets"]["board"]["term_type"] = "vt100"
        from remote_mng.config import atomic_json
        atomic_json(manager.config.path, config)
    assert not manager.session_prepare_get(sid, "hi1712")["current"]
    with pytest.raises(RemoteError) as stale:
        await manager.session_prepare(sid, ["mdbctl"], token, "stale")
    assert stale.value.code == "session_target_changed" and len(terminal.writes) == count


async def test_partially_executed_failing_profile_rechecks_every_tool(shell):
    manager, _, sid, token = shell
    await enable(shell)
    hi1712(manager)
    probes = ProbeResponses(shell)
    probes.partial_load = True
    result = await request(shell)
    assert result["profile_load"] == "failed" and result["state"] == "partial"
    assert result["tools"]["ipmitool"]["before"] == "command"
    assert result["tools"]["ipmitool"]["after"] == "unresolved"
    assert result["tools"]["ipmitool"]["before_probe"] == {
        "resolution": "command", "startup": "verified", "exit_code": 0, "reason": None}
    assert result["tools"]["ipmitool"]["after_probe"] == {
        "resolution": "unresolved", "startup": "not_checked", "exit_code": 1, "reason": "not_resolved"}
    assert result["tools"]["mdbctl"]["startup"] == "verified" and probes.loads == 1
    denied = await manager.session_exec(sid, "ipmitool -V", token, "test-ipmitool",
                                        prepared_tool="ipmitool", prepared_request_id="tools")
    assert denied["error"]["code"] == "tool_preparation_required" and not denied["written"]


async def test_concurrent_retry_of_timed_out_load_observes_same_frame(shell):
    manager, terminal, sid, _ = shell
    await enable(shell)
    hi1712(manager)
    probes = ProbeResponses(shell)
    probes.hold_load = True
    first, duplicate = await asyncio.gather(request(shell, timeout=0.15), request(shell, timeout=0.15))
    assert first == duplicate and first["state"] == first["profile_load"] == "unknown"
    assert first["reason"] == "observation_timeout" and probes.loads == 1
    assert first["resume_action"] == {"method": "session.prepare", "params": {
        "id": sid, "tools": ["ipmitool", "mdbctl"], "request_id": "tools"}}
    assert manager.session_prepare_get(sid, "tools") == first
    terminal.queue.put_nowait(probes.load_frame)
    final = await request(shell)
    assert final["state"] == "succeeded" and probes.loads == 1
    assert await request(shell) == final


async def test_new_request_cannot_repeat_a_profile_of_unknown_effect(shell):
    manager, terminal, sid, token = shell
    await enable(shell)
    hi1712(manager)
    probes = ProbeResponses(shell, installed=False)
    probes.hold_load = True
    original = await request(shell, names=["mdbctl"], timeout=.1)
    assert original["profile_load"] == "unknown" and "resume_action" in original
    terminal.response = None
    await manager.session_interrupt(sid, token)
    assert "resume_action" not in manager.session_prepare_get(sid, "tools")
    await enable(shell)
    terminal.response = probes.answer
    later = await request(shell, "new", ["mdbctl"])
    assert later["previous_profile_request_id"] == "tools" and later["reason"] == "previous_profile_load_unknown"
    assert later["state"] == "unknown" and later["profile_load"] == "unknown" and probes.loads == 1


async def test_restart_during_load_keeps_unknown_receipt_without_resending(shell, tmp_path):
    manager, terminal, sid, token = shell
    await enable(shell)
    hi1712(manager)
    probes = ProbeResponses(shell)
    probes.hold_load = True
    pending = asyncio.create_task(request(shell, timeout=.4))
    await asyncio.wait_for(probes.hold.wait(), 2)
    # Snapshot the exact durable state a new daemon sees after abrupt loss of the running observer.
    recovered_home = tmp_path / "recovered"
    recovered_home.mkdir()
    shutil.copyfile(manager.config.path, recovered_home / manager.config.path.name)
    with sqlite3.connect(recovered_home / "state.sqlite3") as snapshot:
        manager.store.db.backup(snapshot)
    snapshot.close()
    recovered = Manager(recovered_home)
    count = len(terminal.writes)
    try:
        record = recovered.session_prepare_get(sid, "tools")
        assert record["state"] == record["profile_load"] == "unknown" and record["shell_state"] == "lost"
        assert not record["current"] and "resume_action" not in record and record["reason"] == "local_manager_restarted"
        assert record == await recovered.session_prepare(sid, ["ipmitool", "mdbctl"], token, "tools")
        assert len(terminal.writes) == count and probes.loads == 1
    finally:
        await recovered.close()
        await pending


async def test_confirmed_management_or_login_prompt_is_never_sent_posix_input(shell):
    manager, terminal, sid, token = shell
    for prompt in ("\nlogin: ", "\niBMC:/->", "\n% "):
        manager.store.append(sid, prompt)
        with pytest.raises(RemoteError) as declined:
            await manager.session_shell_enable(sid, token, confirm_posix=True)
        assert declined.value.details["business_input"] == "not_sent"
    assert not terminal.writes


async def test_ibmc_selection_rejects_shell_but_observed_posix_conflict_allows_generic_probe(shell):
    manager, terminal, sid, token = shell
    binding = manager.target_check_binding("board")
    set_environment(manager, "board", "ibmc-cli", binding["target_generation"], binding["target_config_fingerprint"])
    with pytest.raises(RemoteError) as refused:
        await enable(shell)
    assert refused.value.code == "management_cli" and not terminal.writes
    manager.store.put({"id": inspection_id("board", binding["target_generation"]), "kind": "target_inspection",
                       "target": "board", **binding, "environment": {
                           "entry": {"value": "posix", "source": "shell_probe"}}})
    await enable(shell)
    probes = ProbeResponses(shell, ipmi=True, installed=False)
    result = await request(shell)
    assert result["binding"]["conflict"] and result["profile_load"] == "not_applicable" and probes.loads == 0
    assert result["current"] and result["tools"]["ipmitool"]["startup"] == "verified"


async def test_takeover_does_not_continue_source_or_reuse_cached_receipt(shell):
    manager, _, sid, _ = shell
    await enable(shell)
    hi1712(manager)
    probes = ProbeResponses(shell)
    probes.hold_load = True
    preparing = asyncio.create_task(request(shell, timeout=5))
    await asyncio.wait_for(probes.hold.wait(), 2)
    own = await manager.session_claim(sid, force=True, controller="developer:abcdefghijklmnop")
    await asyncio.gather(preparing, return_exceptions=True)
    receipt = manager.session_prepare_get(sid, "tools")
    assert receipt["state"] == "unknown" and not receipt["current"] and probes.loads == 1
    await manager.session_release(sid, own["control_token"])
    await manager.session_claim(sid)
    assert not manager.session_prepare_get(sid, "tools")["current"]


async def test_reviewed_interrupt_during_preparation_keeps_the_original_uncertain_receipt(shell):
    manager, terminal, sid, _ = shell
    await enable(shell)
    hi1712(manager)
    probes = ProbeResponses(shell)
    probes.hold_load = True
    preparing = asyncio.create_task(request(shell, timeout=5))
    await asyncio.wait_for(probes.hold.wait(), 2)
    review = manager.session_get(sid)
    terminal.response = None
    taken = await manager.session_takeover(
        sid, True, "developer:abcdefghijklmnop", review["control_changed_at"], interrupt=True,
        expected_input_generation=review["input_generation"], expected_operation_id=review["shell"]["active_operation"])
    await preparing
    receipt = manager.session_prepare_get(sid, "tools")
    assert taken["interrupt"] == {"operation_id": receipt["id"], "outcome": "sent", "process_state": "unknown"}
    assert terminal.writes[-1] == "\x03"
    assert receipt["state"] == receipt["profile_load"] == "unknown" and "resume_action" not in receipt


async def test_takeover_while_preparation_is_queued_records_no_input(shell):
    manager, terminal, sid, _ = shell
    await enable(shell)
    hi1712(manager)
    probes = ProbeResponses(shell)
    before = len(terminal.writes)
    original, duplicate, takeover = await asyncio.gather(
        request(shell), request(shell),
        manager.session_claim(sid, force=True, controller="developer:abcdefghijklmnop"))
    assert takeover["controller"].startswith("developer:")
    assert original == duplicate == manager.session_prepare_get(sid, "tools")
    assert original["state"] == "failed" and original["phase"] == "not_sent" and not original["current"]
    assert len(terminal.writes) == before and probes.loads == 0


async def test_changed_shell_flags_keep_verified_load_but_stop_probes(shell):
    manager, terminal, sid, _ = shell
    await enable(shell)
    hi1712(manager)
    probes = ProbeResponses(shell)
    probes.flags = "ehi"
    result = await request(shell)
    assert not result["current"] and result["state"] == "unknown"
    assert result["reason"] == "shell_settings_changed" and result["profile_load"] == "loaded_this_session"
    assert manager.session_get(sid)["shell"]["state"] == "lost"
    assert probes.loads == 1 and len(terminal.writes) == 4


async def test_real_posix_alias_activation_only_in_original_session(real_shell, tmp_path, monkeypatch):
    manager, _, sid, token = real_shell
    hi1712(manager)
    counter = tmp_path / "load-counter"
    stub = tmp_path / "tool"
    stub.write_text("#!/bin/sh\nprintf 'Usage: help\\nUsage: lsmc\\n'\n")
    stub.chmod(0o755)
    profile = tmp_path / "fixture-profile"
    profile.write_text(f"printf x >> {shlex.quote(str(counter))}\nalias mdbctl={shlex.quote(str(stub))}\n")
    monkeypatch.setattr("remote_mng.session_prepare._PROFILE", str(profile))
    result = await request(real_shell, names=["mdbctl"], timeout=2)
    assert result["current"] and result["tools"]["mdbctl"]["after"] == "alias"
    assert result["tools"]["mdbctl"]["startup"] == "verified" and counter.read_text() == "x"
    marker = tmp_path / "command-counter"
    query = f"mdbctl help && printf x >> {shlex.quote(str(marker))}"
    params = dict(id=sid, command=query, control_token=token, request_id="real-query",
                  timeout=2, prepared_request_id="tools", prepared_tool="mdbctl")
    command = await manager.session_exec(**params)
    assert await manager.session_exec(**params) == command and marker.read_text() == "x"
    assert command["state"] == "succeeded" and "Usage: lsmc" in command["observation"]["data"]
    assert (await request(real_shell, "new-check", ["mdbctl"], timeout=2))["profile_load"] == "not_needed"
    assert counter.read_text() == "x"

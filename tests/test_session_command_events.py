"""Shared command evidence on no-echo SSH, including older stored events."""
import asyncio
import json
import re

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import asyncssh
import pytest

from remote_mng.core import Manager
from remote_mng.dashboard import install_dashboard
from remote_mng.session_collaboration import COMMAND_PREVIEW_LIMIT


class LocalSSH(asyncssh.SSHServer):
    def begin_auth(self, username):
        return False


@pytest.fixture
async def quiet_ssh(tmp_path):
    received = []
    finish_command = asyncio.Event()

    async def process(proc):
        proc.stdout.write("READY\n")
        while line := await proc.stdin.readline():
            received.append(line)
            nonce = re.search(r"RMG:([0-9a-f]+):", line)
            if nonce:
                prefix = "\x1eRMG:" + nonce[1] + ":"
                if "fixture_exit_1" in line:
                    proc.stdout.write(prefix + "BEGIN\x1fsuccess 中文\n")
                    await finish_command.wait()
                    proc.stdout.write(prefix + "END:1:hi:0:1\x1f")
                else:
                    response = (prefix + "READY:hi:0:1\x1f" if "READY" in line else
                                prefix + "BEGIN\x1fRESULT\n" + prefix + "END:0:hi:0:1\x1f")
                    proc.stdout.write(response)
            else:
                proc.stdout.write("ACK\n")

    key = asyncssh.generate_private_key("ssh-ed25519")
    async with await asyncssh.create_server(LocalSSH, "127.0.0.1", 0, server_host_keys=[key],
                                            process_factory=process, line_editor=False) as server:
        port = server.get_port()
        known_hosts = tmp_path / "known_hosts"
        known_hosts.write_text(f"[127.0.0.1]:{port} " + key.export_public_key().decode(), encoding="utf-8")
        manager = Manager(tmp_path / "state")
        try:
            manager.config.put("board", {"protocol": "ssh", "host": "127.0.0.1", "port": port, "username": "demo",
                                         "known_hosts": str(known_hosts), "client_keys": [], "ssh_config": []})
            opened = await manager.session_open("board", source={"kind": "agent", "id": "one"})
            await manager.session_wait(opened["id"], "READY", timeout=3)
            yield manager, opened["id"], opened["control_token"], received, finish_command
        finally:
            await manager.close()


async def test_agent_command_and_original_shell_text_are_visible_without_echo(quiet_ssh):
    manager, sid, token, received, _ = quiet_ssh
    baseline = await manager.session_observe(sid)
    redactor = manager.sessions[sid].redactor
    redactor.add("fixture-secret")
    original = "show fixture-secret \x1b[31mresult\u202e"
    assert (await manager.session_step(sid, original, token, "step-1", "ACK", timeout=3))["written"]
    await manager.session_shell_enable(sid, token, confirm_posix=True, timeout=3)
    shell_command = "printf '%s' 'ok'"
    result = await manager.session_exec(sid, shell_command, token, "exec-1", timeout=3)
    assert result["exit_code"] == 0
    args = {"id": sid, "offset": baseline["output"]["next_offset"], "after_event": baseline["next_event"]}
    page = await manager.dispatch("session.observe", args)
    inputs = [event for event in page["events"] if event["kind"] == "input"]
    step, probe, shell = inputs
    assert step["command"] == "show [REDACTED] \\x1b[31mresult\\u202e" and step["request_id"] == "step-1"
    assert "command" not in probe and "request_id" not in probe
    assert shell["command"] == shell_command and shell["request_id"] == "exec-1"
    assert shell["command_text"] == shell_command
    assert shell["command_receipt"] == {"id": result["id"], "state": "succeeded", "exit_code": 0,
                                         "output_range": result["output_range"]}
    assert [event["command_receipt"] for event in page["events"] if event["kind"] == "command_update"] == [
        shell["command_receipt"]
    ]
    assert shell_command not in page["output"]["data"] and "show" not in page["output"]["data"]
    assert received[0].strip() == original and len(received) == 3
    assert any("eval" in line and "BEGIN" in line for line in received)
    assert all("RMG:" not in e.get("command", "") for e in inputs)
    assert (await manager.dispatch("session.observe", args))["events"] == page["events"]
    assert not (await manager.session_observe(sid, after_event=page["next_event"]))["events"]
    assert len(received) == 3


async def test_live_shell_result_updates_original_input_without_guessing_from_output(quiet_ssh):
    manager, sid, token, received, finish_command = quiet_ssh
    await manager.session_shell_enable(sid, token, confirm_posix=True, timeout=3)
    initial = await manager.session_observe(sid)
    task = asyncio.create_task(manager.session_exec(sid, "fixture_exit_1", token, "live", timeout=3))
    try:
        await manager.session_wait(sid, "success 中文", timeout=3)
        running = await manager.session_observe(
            sid, offset=initial["output"]["next_offset"], after_event=initial["next_event"],
        )
        sent, = running["events"]
        assert sent["kind"] == "input" and sent["request_id"] == "live"
        receipt = sent["command_receipt"]
        assert receipt == {"id": receipt["id"], "state": "running", "exit_code": None, "output_range": None}
    finally:
        finish_command.set()
        result = await task
    tail = manager.session_read(sid)["next_offset"]
    update = await manager.session_observe(sid, offset=tail, after_event=running["next_event"], wait=1)
    assert update["output"]["data"] == ""
    completed, = update["events"]
    assert completed["kind"] == "command_update" and completed["cursor"] == sent["cursor"]
    assert completed["command_receipt"] == {"id": receipt["id"], "state": "failed", "exit_code": 1,
                                              "output_range": result["output_range"]}
    assert "command" not in completed and "command_text" not in completed
    start, end = (result["output_range"][key] for key in ("start", "end"))
    result_bytes = result["observation"]["data"].encode("utf-8")
    assert "success 中文".encode("utf-8") in result_bytes
    assert manager.session_read(sid, offset=start, limit=end - start)["data"].encode("utf-8") == result_bytes
    assert (await manager.session_exec(sid, "fixture_exit_1", token, "live"))["id"] == receipt["id"]
    assert not (await manager.session_observe(sid, after_event=update["next_event"]))["events"]
    assert sum("fixture_exit_1" in line for line in received) == 1


async def test_sensitive_shell_commands_expose_receipt_without_copy_text(quiet_ssh):
    manager, sid, token, _, _ = quiet_ssh
    await manager.session_shell_enable(sid, token, confirm_posix=True, timeout=3)
    initial = await manager.session_observe(sid)
    command = "printf 'sensitive-fixture-command'"
    result = await manager.session_exec(sid, command, token, "sensitive", sensitive=True, timeout=3)
    sent, complete = (await manager.session_observe(sid, after_event=initial["next_event"]))["events"]
    assert sent["command_hidden"] and "command" not in sent and "command_text" not in sent
    assert "byte_length" not in sent and "sensitive-fixture-command" not in str([sent, complete])
    assert sent["command_receipt"] == complete["command_receipt"]
    assert sent["command_receipt"]["id"] == result["id"]


async def test_browser_inline_frames_follow_bytes_before_events_and_survive_split_pages(quiet_ssh, monkeypatch):
    manager, sid, token, received, finish_command = quiet_ssh
    await manager.session_shell_enable(sid, token, confirm_posix=True, timeout=3)
    terminal = manager.sessions[sid].terminal
    manager.sessions[sid].redactor.add("inline-known-secret")
    allow_ack = asyncio.Event()
    write = terminal.write

    async def delayed_ack(data):
        await write(data)
        if "fixture_exit_1" in data:
            await allow_ack.wait()

    monkeypatch.setattr(terminal, "write", delayed_ack)
    baseline = await manager.session_observe(sid)
    command = "fixture_exit_1 中文 inline-known-secret\nprintf '\\n' \u202e"
    task = asyncio.create_task(manager.session_exec(sid, command, token, "inline", timeout=3))
    auth = "terminal-fixture-" + "x" * 40
    app = web.Application()
    install_dashboard(app, manager, auth, lambda: {})
    path = f"/ui/api/sessions/{sid}/observe"
    headers = {"Authorization": "Bearer " + auth}
    try:
        await manager.session_wait(sid, "success 中文", timeout=3)
        raw = manager.session_read(sid)["data"].encode()
        begin = re.search(rb"\x1eRMG:([a-f0-9]{32}):BEGIN\x1f", raw)
        assert begin is not None
        origin = baseline["output"]["next_offset"]
        split = begin.end() - 1
        args = {"offset": origin, "after_event": baseline["next_event"], "limit": split - origin}
        async with TestClient(TestServer(app)) as client:
            first = await client.get(path, params=args, headers=headers)
            assert first.status == 200
            page = (await first.json())["result"]
            assert page["output"]["data"].encode() == raw[origin:split]
            assert page["output"]["next_offset"] == split
            assert page["output"]["command_frames"] == [] and page["events"] == []
            second = await client.get(path, params={**args, "offset": split, "limit": 65536}, headers=headers)
            page = (await second.json())["result"]
            assert page["output"]["data"].encode() == raw[split:]
            assert page["output"]["next_offset"] == len(raw) and page["events"] == []
            frame, = page["output"]["command_frames"]
            assert frame == {"offset": begin.start(), "nonce": begin[1].decode(),
                             "id": manager.shell_commands.record_id(sid, "inline"), "hidden": False,
                             "command": "fixture_exit_1 中文 [REDACTED]\nprintf '\\n' \\u202e"}
            assert "inline-known-secret" not in json.dumps(page)
            assert "command_frames" not in (await manager.session_observe(sid))["output"]
    finally:
        allow_ack.set()
        finish_command.set()
        outcome = await task
    assert outcome["exit_code"] == 1 and sum("fixture_exit_1" in line for line in received) == 1


async def test_browser_frame_replay_uses_original_receipt_and_retained_binding(tmp_path):
    from remote_mng.session_shell import PROTOCOL

    sid = "inline-history"
    manager = Manager(tmp_path)
    nonce, unlinked = "a" * 32, "b" * 32
    begin = f"\x1eRMG:{nonce}:BEGIN\x1f"
    plain = f"\x1eRMG:{unlinked}:BEGIN\x1f"
    raw = ("前序" + plain + begin + "output\n").encode()
    start = raw.index(begin.encode())
    command_id = manager.shell_commands.record_id(sid, "private")
    try:
        manager.store.put({"id": sid, "kind": "session", "state": "closed"})
        manager.store.put({"id": command_id, "kind": "session_exec", "session_id": sid,
                           "request_id": "private", "protocol": PROTOCOL, "nonce": nonce, "cursor": 0,
                           "sensitive": True, "command": "example must stay out of metadata",
                           "output_range": {"start": start + len(begin), "end": len(raw)}})
        manager.store.put({"id": manager.shell_commands.record_id("other-session", "unlinked"), "kind": "session_exec",
                           "session_id": "other-session", "request_id": "unlinked", "protocol": PROTOCOL,
                           "nonce": unlinked, "cursor": 0, "sensitive": False, "command": "wrong session"})
        manager.store.append(sid, raw)
        manager.store.append(sid, begin + "a later duplicate\n")

        def frames(offset=0, limit=65536):
            page = manager.store.read(sid, offset=offset, limit=limit)
            return manager.collaboration.command_frames(sid, page)

        expected = [{"offset": start, "nonce": nonce, "id": command_id, "hidden": True}]
        assert frames() == expected
        # The earlier receipt is never attached to a later replayed marker.
        assert frames(len(raw)) == []
        # 43 bytes of lookbehind are sufficient when only the final delimiter
        # is present in the current page.
        assert frames(start + len(begin) - 1, 1) == expected
        manager.store.max_log_bytes = 45
        manager.store.append(sid, "tail")
        assert manager.store.read(sid)["gap"] and frames() == []
    finally:
        await manager.close()


async def test_only_complete_nonraw_agent_lines_get_a_bounded_command(quiet_ssh):
    manager, sid, token, _, _ = quiet_ssh
    after = (await manager.session_observe(sid))["next_event"]
    manager.sessions[sid].redactor.add("secret")
    await manager.session_write(sid, "show secret " + "中" * 1500, token, newline=True)
    await manager.session_write(sid, "typed-only", token)
    await manager.session_write(sid, "raw-line", token, newline=True, raw=True)
    await manager.session_write(sid, "\x03", token, newline=True)
    await manager.session_write(sid, "sec-line", token, newline=True, sensitive=True)
    await manager.session_step(sid, "sec-step", token, "private", "ACK", sensitive=True, timeout=3)
    with manager.testing.internal():
        await manager.session_write(sid, "internal-line", token, newline=True)
    human = await manager.session_claim(sid, True, controller="developer:" + "x" * 32)
    await manager.session_step(sid, "human-draft", human["control_token"], "human", "ACK", timeout=3)
    page = await manager.session_observe(sid, after_event=after)
    events = [e for e in page["events"] if e["kind"] == "input"]
    assert events[0]["command"].startswith("show [REDACTED] ") and events[0]["command_truncated"]
    assert len(events[0]["command"]) == COMMAND_PREVIEW_LIMIT
    assert all("command" not in e for e in events[1:])
    assert all(e["command_hidden"] and "byte_length" not in e for e in events[4:6])
    assert all(text not in str(events) for text in ("sec-line", "sec-step", "typed-only", "human-draft"))


async def test_existing_step_events_link_only_to_exact_non_sensitive_receipt(tmp_path):
    manager = Manager(tmp_path)
    sid = "historic"
    actor = {"kind": "cli", "id": None, "name": None}
    try:
        manager.store.put({"kind": "session", "id": sid, "state": "closed"})
        def old_event(rid, mode="step", **fields):
            data = {"kind": "input", "mode": mode, "actor": actor, "outcome": "input_sent", "cursor": 2,
                    "request_id": rid, **fields}
            with manager.store.db:
                manager.store.db.execute("INSERT INTO terminal_events(session_id,data) VALUES(?,?)", (sid, json.dumps(data)))

        def old_receipt(rid, value, sensitive=False, cursor=2):
            manager.store.put({"id": manager.step_record_id(sid, rid), "kind": "session_step", "session_id": sid,
                               "request_id": rid, "cursor": cursor, "sensitive": sensitive, "input": value})

        old_receipt("good", "old\x00line")
        old_event("good", byte_length=9)
        old_receipt("private", "never expose", sensitive=True)
        old_event("private", byte_length=12)
        old_receipt("mismatch", "wrong occurrence", cursor=42)
        old_event("mismatch", byte_length=10)
        old_event(None, mode="shell", byte_length=200)
        old_event("bad/request", byte_length=3)
        old_event("missing", byte_length=2)
        page = await manager.session_observe(sid)
        events = page["events"]
        assert events[0]["command"] == "old\\x00line"
        assert events[1]["command_hidden"] and "byte_length" not in events[1]
        assert "never expose" not in str(events) and all("command" not in e for e in events[1:])
        assert page["next_event"] == events[-1]["sequence"]
    finally:
        await manager.close()

"""Read-only terminal selection, private output boundaries and Agent entry points."""
# ruff: noqa: F811 -- pytest injects the imported fixture.
import json
from types import SimpleNamespace

import pytest

from remote_mng import cli, mcp_server
from remote_mng.client import Client
from remote_mng.errors import RemoteError
from remote_mng.session_shell import frame_command
from remote_mng.terminal_look import look
from test_sessions_v02 import Terminal, connected, wait_for_output  # noqa: F401


def _row(sid, target="board", state="open"):
    return {
        "id": sid, "target": target, "state": state, "cursor": 14, "control_state": "owned",
        "controller_source": {"kind": "console", "id": "private-tab", "name": "private-name"},
        "control_token": "private-control", "command": "private-command", "handoff": {"requests": ["private-code"]},
        "profile": {"enter": "private-enter"}, "shell": {"state": "ready", "flags": "private-flags"},
    }


class Reader:
    def __init__(self, *rows, viewed=None):
        self.active = rows
        self.history = [_row("archived", state="disconnected")]
        self.viewed = viewed
        self.calls = []

    async def call(self, method, params):
        self.calls.append(method)
        if method == "session.page":
            assert params == {"limit": 1}
            return {"active": self.active, "history": self.history}
        if method == "session.viewed":
            if isinstance(self.viewed, Exception):
                raise self.viewed
            return self.viewed
        selected = next(row for row in [*self.active, *self.history] if row["id"] == params["id"])
        if method == "session.get":
            return selected
        assert method == "session.observe" and params["wait"] == 0 and params["limit"] <= 65536
        assert params["after_event"] == 2**53 - 1
        return {"session": selected, "events": [{"command": "private-event"}], "output": {
            "id": selected["id"], "data": "first\nlast: " + selected["id"], "offset": 0, "next_offset": 14, "gap": False,
            "log_truncated": False, "truncated": False, "eof": True, "data_base64": "private-raw",
        }}


@pytest.mark.parametrize("hint", [
    {"ids": []}, {"ids": ["archived"]}, {"ids": ["one", "two"]}, {"ids": ["one", "missing"]},
    {"ids": "one"}, None, RemoteError("unknown_method", "Old manager"),
])
async def test_multiple_terminals_disclose_only_short_candidates(hint):
    reader = Reader(_row("one"), _row("two", "second"), _row("opening", state="pending"), viewed=hint)
    result = await look(reader)
    assert result["state"] == "selection_required" and "output" not in result
    assert [row["session_id"] for row in result["candidates"]] == ["one", "two"]
    assert reader.calls == ["session.page", "session.viewed"]
    assert "private" not in str(result) and "archived" not in str(result)


async def test_exact_selectors_and_focused_browser_have_distinct_scopes():
    reader = Reader(_row("one"), _row("two"), _row("three", "board2"), viewed={"ids": ["two"]})
    assert (await look(reader, "board"))["state"] == "selection_required"
    assert (await look(reader, "Board"))["state"] == "no_active_session"
    assert reader.calls == ["session.page", "session.page"]
    assert (await look(reader, "board2"))["selected_by"] == "target"
    assert "session.viewed" not in reader.calls
    result = await look(reader)
    assert result["selected_by"] == "browser" and result["output"]["text"].endswith("two")
    assert result["input_owner"] == "console" and not result["history"] and "private" not in str(result)
    reader.calls.clear()
    with pytest.raises(RemoteError, match="不匹配"):
        await look(reader, "board", "three")
    assert reader.calls == ["session.get"]


async def test_history_is_never_implicit_even_on_disconnect(connected):
    manager, _, sid, token = connected
    manager.store.append(sid, "fixture-history")
    reader = SimpleNamespace(call=manager.dispatch)

    async def disconnect(method, params):
        if method == "session.observe":
            await manager.session_close(sid, token)
        return await manager.dispatch(method, params)

    for client in (SimpleNamespace(call=disconnect), reader):
        result = await look(client, "board")
        assert result["state"] == "no_active_session" and "fixture-history" not in str(result)
    result = await look(reader, session_id=sid)
    assert result["history"] and result["session_state"] == "closed"
    assert result["selected_by"] == "session" and result["output"]["text"] == "fixture-history"


async def test_full_catalog_is_not_limited_by_history_page_size(connected, monkeypatch):
    manager, _, sid, _ = connected

    async def open_terminal(*args, **kwargs):
        return Terminal()

    monkeypatch.setattr("remote_mng.transports.open_terminal", open_terminal)
    for _ in range(31):
        await manager.session_open("board")
    for n in range(110):
        manager.store.put({"kind": "session", **_row(f"archived-{n}", state="closed")})
    reader = SimpleNamespace(call=manager.dispatch)
    result = await look(reader)
    assert result["state"] == "selection_required"
    assert {row["session_id"] for row in result["candidates"]} == set(manager.sessions)
    assert len(result["candidates"]) == 32
    manager.terminal_views.report("private-tab", sid, 1)
    focused = await look(reader)
    assert focused["selected_by"] == "browser" and focused["session_id"] == sid


async def test_an_incomplete_catalog_cannot_imply_unique_terminal():
    async def partial(method, params):
        assert method == "session.page"
        return {"active": [_row("one")], "active_total": 2}

    result = await look(SimpleNamespace(call=partial))
    assert result["state"] == "selection_required" and "output" not in result


async def test_an_observation_must_belong_to_the_selected_terminal():
    reader = Reader(_row("one"))

    async def mismatched(method, params):
        result = await reader.call(method, params)
        if method == "session.observe":
            result["output"]["id"] = "other"
        return result

    with pytest.raises(RemoteError, match="重新选择"):
        await look(SimpleNamespace(call=mismatched))


async def test_busy_terminal_advances_at_most_twice_and_marks_remaining_lag(connected):
    manager, _, sid, _ = connected
    reads = []

    async def advancing(method, params):
        if method == "session.observe":
            reads.append(params["offset"])
            manager.store.append(sid, "progress\n" * 9000)
        return await manager.dispatch(method, params)

    output = (await look(SimpleNamespace(call=advancing), lines=2))["output"]
    assert len(reads) == 2 and reads[1] > reads[0]
    assert output["more_available"] and output["truncated"]
    assert output["next_offset"] < manager.store.size(sid)


async def test_live_human_lease_and_sensitive_input_are_untouched(connected):
    manager, terminal, sid, _ = connected
    lease = await manager.session_claim(sid, force=True, controller="developer:private-tab-123456")
    await manager.session_write(sid, "private-sensitive", lease["control_token"], sensitive=True)
    terminal.queue.put_nowait("private-")
    terminal.queue.put_nowait("sensitive\r\n\x1b[31m中文\x1b[0m\r\nPermission denied\r\n")
    await wait_for_output(manager, sid, "Permission denied")
    before = manager.session_get(sid)
    events = manager.collaboration.events(sid, 0)
    result = await look(SimpleNamespace(call=manager.dispatch))
    assert result["state"] == "observed" and result["selected_by"] == "only_active"
    assert result["input_owner"] == "console" and result["control_state"] == "owned"
    assert result["output"]["text"] == "[REDACTED]\n中文\nPermission denied"
    assert result["output"]["redacted"] and result["diagnostics"] == ["permission_denied"]
    assert "private" not in str(result) and lease["control_token"] not in str(result)
    assert manager.session_get(sid) == before and manager.collaboration.events(sid, 0) == events
    assert terminal.writes == ["private-sensitive"] and manager.sessions[sid].token == lease["control_token"]


async def test_control_strings_wrapper_and_common_credentials_are_not_forwarded(connected):
    manager, _, sid, _ = connected
    nonce = "a" * 32
    manager.store.append(sid, (
        "\x1b]52;c;private-clipboard\x07\x1bPprivate-graphic\x1b\\\x9d8;;private-link\x9c"
        "\x1b[2J实\u202e际\x00文本\r\n"
        + frame_command("echo private-wrapper", nonce) + "\r\n"
        + f"\x1eRMG:{nonce}:BEGIN\x1f正常\x1eRMG:{nonce}:END:0:sh:fixture\x1f\r\n"
        + 'password="private value"\nTOKEN=\x1b[31mprivate-token\x1b[0m\nAuthorization: Bearer private-access\n'
        + "-----BEGIN PRIVATE KEY-----\nprivate-key-material\n-----END PRIVATE KEY-----\n"
        + "http://127.0.0.1:1234/ui/#private-url\n结果\x1b]0;private-title"
    ))
    result = await look(SimpleNamespace(call=manager.dispatch))
    text = result["output"]["text"]
    assert text.startswith("实际文本\n正常\n") and text.endswith("结果")
    assert "private" not in str(result).lower() and nonce not in text
    assert all(char.isprintable() or char == "\n" for char in text)


async def test_tail_limits_utf8_retention_gap_and_cursor(connected, monkeypatch):
    manager, _, sid, _ = connected
    reader = SimpleNamespace(call=manager.dispatch)
    assert "no_visible_output" in (await look(reader))["diagnostics"]
    end = manager.store.append(sid, ("测" * 300 + "\r\n") * 100 + "尾部")
    result = (await look(reader, lines=200))["output"]
    assert result["truncated"] and not result["gap"] and result["next_offset"] == end
    assert 16000 < len(result["text"].encode()) <= 16384 and "\ufffd" not in result["text"]
    assert result["text"].endswith("\n尾部")
    monkeypatch.setenv("RMG_MAX_LOG_BYTES", "128")
    end = manager.store.append(sid, "\n结束\n")
    result = (await look(reader, lines=1))["output"]
    assert result["text"] == "结束" and result["next_offset"] == end
    assert result["gap"] and result["log_truncated"] and result["truncated"]


@pytest.mark.parametrize("fragment", [
    "password=private-incomplete\n", "\x1b]52;c;private\nprivate\x07", "\x1bPprivate\nprivate\x1b\\",
    "\x9dprivate\nprivate\x9c", "\x1bPprivate\nprivate\x07private\x1b\\",
    "-----BEGIN PRIVATE KEY-----\nprivate\nprivate\n-----END PRIVATE KEY-----\n",
])
async def test_truncated_prefix_never_forwards_partial_credentials_or_control_payloads(connected, monkeypatch, fragment):
    manager, _, sid, _ = connected
    retained = fragment[fragment.index("private"):] + "visible"
    monkeypatch.setenv("RMG_MAX_LOG_BYTES", str(2 * len(retained.encode())))
    manager.store.append(sid, "padding" * 100 + fragment + "visible")
    result = await look(SimpleNamespace(call=manager.dispatch))
    assert result["output"]["gap"] and result["output"]["text"] == "visible"
    assert "private" not in str(result)


def test_cli_does_not_start_a_manager_or_create_an_unused_home(tmp_path, capsys):
    home = tmp_path / "unused"
    for args in (["--lines", "0"], ["--lines", "201"], ["--session", ""], [""], ["--lines", "1.5"]):
        assert cli.main(["--home", str(home), "look", "--json", *args]) == 2
        assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_arguments"
    assert cli.main(["--home", str(home), "look", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "daemon_not_running"
    assert not home.exists()


def test_cli_and_schema_expose_bounded_observation_and_exit_codes(tmp_path, capsys, monkeypatch):
    reader = Reader(_row("one"), _row("two"))
    (tmp_path / "runtime").mkdir()

    async def read(self, method, params):
        assert not self.autostart
        return await reader.call(method, params)

    monkeypatch.setattr(Client, "call", read)
    args = ["--json", "--home", str(tmp_path), "look", "board"]
    assert cli.main(args) == 2
    assert json.loads(capsys.readouterr().out)["state"] == "selection_required"
    assert cli.main([*args, "--lines", "1", "--session", "one"]) == 0
    assert json.loads(capsys.readouterr().out)["output"]["text"] == "last: one"
    assert "look" in cli.command_schema()["cli"]["commands"]


@pytest.mark.parametrize("compact", [False, True])
async def test_mcp_look_is_read_only_and_cannot_start_daemon(tmp_path, monkeypatch, compact):
    from mcp.server.mcpserver.exceptions import ToolError
    reader = Reader(_row("one"), _row("two"))

    async def read(self, method, params):
        assert not self.autostart
        return await reader.call(method, params)

    monkeypatch.setattr(Client, "call", read)
    server = mcp_server.create_server(tmp_path, compact=compact)
    tool = next(tool for tool in await server.list_tools() if tool.name == "terminal_look")
    assert tool.annotations.read_only_hint and not tool.annotations.destructive_hint
    assert set(tool.input_schema["properties"]) == {"target", "session_id", "lines"}
    response = await server.call_tool("terminal_look", {})
    assert response.structured_content["state"] == "selection_required" and "private" not in str(response)
    selected = await server.call_tool("terminal_look", {"session_id": "archived", "lines": 1})
    assert selected.structured_content["history"] and selected.structured_content["output"]["text"] == "last: archived"
    with pytest.raises(ToolError, match="invalid_arguments"):
        await server.call_tool("terminal_look", {"lines": 201})

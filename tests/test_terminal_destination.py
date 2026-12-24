"""User-directed navigation never needs a device connection or a private link in chat."""
import json
from urllib.parse import parse_qs, urlsplit
import webbrowser

import pytest

from remote_mng import cli, mcp_server
from remote_mng.client import Client
from remote_mng.console_destination import resolve_destination, with_destination
from remote_mng.errors import RemoteError
from remote_mng.terminal_views import TerminalViews


@pytest.fixture
def console(tmp_path, monkeypatch):
    for key in ("RMG_WEB_IDE_PROXY_URI", "VSCODE_PROXY_URI", "CODESPACES",
                "CODESPACE_NAME", "GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("RMG_HOME", str(tmp_path))
    calls, opened = [], []

    async def call(self, method, params):
        calls.append(method)
        if method == "session.get":
            if params["id"] == "removed":
                raise RemoteError("not_found", "missing session")
            return {"id": params["id"], "target": "板卡-1", "state": "closed", "control_token": "hidden"}
        if method == "target.environment":
            return {"target": params["target"], "target_generation": "gen-1", "target_config_fingerprint": "fp-1"}
        if method == "session.viewed":
            return {"ids": []}
        assert method == "server.ui"
        return {"url": "http://127.0.0.1:12345/ui/#token=private-fixture"}

    monkeypatch.setattr(Client, "call", call)
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url) or True)
    return calls, opened


@pytest.mark.parametrize("flag, name", [("--session", "existing"), ("--device", "板卡-1")])
def test_targeted_cli_opens_exact_view_and_redacts_console_credentials(console, capsys, flag, name):
    calls, opened = console
    assert cli.main(["--json", "ui", flag, name]) == 0
    captured = capsys.readouterr()
    assert not captured.err and "private-fixture" not in captured.out and "hidden" not in captured.out
    receipt = json.loads(captured.out)
    assert receipt["browser_status"] == "requested" and receipt["target"] == "板卡-1" and "url" not in receipt
    assert len(opened) == 1
    url = urlsplit(opened[0])
    assert not url.query and url.path == "/ui/"
    fields = parse_qs(url.fragment)
    assert fields["token"] == ["private-fixture"] and fields["device"] == ["板卡-1"]
    if flag == "--device":
        assert fields["generation"] == ["gen-1"] and fields["fingerprint"] == ["fp-1"]
        assert calls == ["target.environment", "session.viewed", "server.ui"]
    else:
        assert fields["session"] == ["existing"] and receipt["session_id"] == "existing"
        assert calls == ["session.get", "session.viewed", "server.ui"]


def test_browser_failure_provides_local_recovery_not_a_private_link(console, monkeypatch, capsys):
    def fail(url):
        raise RuntimeError("OS error " + url)
    monkeypatch.setattr(webbrowser, "open", fail)
    assert cli.main(["--json", "ui", "--session", "example"]) == 2
    captured = capsys.readouterr()
    assert not captured.err and "private-fixture" not in captured.out
    receipt = json.loads(captured.out)
    assert receipt["browser_status"] == "unavailable"
    assert "ui --session example" in receipt["advice"]


@pytest.mark.parametrize("name", ["removed", "../other", "id&other=x", ""])
def test_invalid_destination_does_not_fall_back_to_some_other_terminal(console, capsys, name):
    calls, opened = console
    assert cli.main(["--json", "ui", "--session", name]) != 0
    assert not opened and "server.ui" not in calls
    assert "private-fixture" not in capsys.readouterr().out


async def test_old_manager_must_not_open_wrong_device(console, monkeypatch):
    calls, opened = console
    async def old(self, method, params):
        if method == "session.get":
            return {"target": "original"}
        raise RemoteError("unknown_method", "old version")
    monkeypatch.setattr(Client, "call", old)
    with pytest.raises(RemoteError, match="管理器") as e:
        await resolve_destination(Client(), session_id="s1")
    assert e.value.code == "unsupported" and not opened


def test_private_forwarding_preserves_single_use_launch():
    target = with_destination({"url": "https://ide.invalid/ui/#launch=one-time"},
                              {"session": "s1", "device": "test"})
    assert parse_qs(urlsplit(target["url"]).fragment) == {"launch": ["one-time"], "session": ["s1"], "device": ["test"]}


def test_auto_detected_interactive_web_ide_keeps_targeted_launch_local(console, monkeypatch, capsys):
    calls, opened = console
    original = Client.call

    async def call(self, method, params):
        if method == "server.ui.web.prepare":
            return {"port": 43741}
        if method == "server.ui.web.open":
            return {"url": params["origin"] + "/ui/#launch=once", "scope": "web_ide_console"}
        return await original(self, method, params)

    monkeypatch.setattr(Client, "call", call)
    monkeypatch.setenv("VSCODE_PROXY_URI", "https://{{port}}.workspace.example.com")
    monkeypatch.setattr(cli, "_console_is_interactive", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: "https://43741.workspace.example.com")
    assert cli.main(["ui", "--session", "existing"]) == 0
    assert "launch=once&session=existing" in capsys.readouterr().out
    assert cli.main(["--json", "ui", "--session", "existing"]) == 2
    output = capsys.readouterr().out
    assert "private-fixture" not in output and "--web-ide" in output
    assert not opened and "server.ui" in calls


@pytest.mark.parametrize("compact", [True, False])
async def test_mcp_destination_never_returns_secret_or_writes_to_remote(console, tmp_path, compact):
    from mcp.server.mcpserver.exceptions import ToolError

    calls, opened = console
    server = mcp_server.create_server(tmp_path, compact=compact)
    result = await server.call_tool("terminal_show", {"session_id": "existing"})
    assert not result.is_error and "requested" in str(result)
    assert "private-fixture" not in str(result) and "hidden" not in str(result)
    assert calls == ["session.get", "session.viewed", "server.ui"] and len(opened) == 1
    for invalid in ({}, {"session_id": "existing", "target": "wrong"}):
        with pytest.raises(ToolError, match="invalid_arguments"):
            await server.call_tool("terminal_show", invalid)
    assert len(opened) == 1


def test_visible_tabs_expire_and_late_reports_do_not_undo_navigation(monkeypatch):
    now = 10
    monkeypatch.setattr("remote_mng.terminal_views.time.monotonic", lambda: now)
    views = TerminalViews()
    views.report("a", "first", 1, "peer")
    assert views.current() == {"ids": ["first", "peer"]}
    views.report("a", "second", 3)
    views.report("a", "first", 2)
    views.report("b", "second", 1)
    assert views.current() == {"ids": ["second"]}
    views.report("b", "third", 2)
    assert views.current() == {"ids": ["second", "third"]}
    views.report("a", None, 5)
    views.report("a", "fourth", 4)
    assert views.current() == {"ids": ["third"]}
    now += 12
    views.report("a", "stale", 3)
    views.report("b", "third", 2)
    assert views.current() == {"ids": []}
    views.report("b", "current", 3)
    for index in range(160):
        views.report(f"closed-{index}", None, 1)
    assert views.current() == {"ids": ["current"]}
    for invalid in (0, True, 2**53, "1"):
        with pytest.raises(RemoteError):
            views.report("a", "s1", invalid)

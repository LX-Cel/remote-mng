"""The browser is optional once the local console address is available."""
import json
import os
import subprocess
import sys
import webbrowser
from types import SimpleNamespace

import pytest

from remote_mng import cli
from remote_mng.errors import RemoteError


@pytest.fixture(autouse=True)
def no_web_ide_environment(monkeypatch):
    for name in ("RMG_WEB_IDE_PROXY_URI", "VSCODE_PROXY_URI", "CODESPACES",
                 "CODESPACE_NAME", "GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def ready(monkeypatch):
    async def dispatch(args):
        return {"url": "http://127.0.0.1:12345/ui/#token=fixture", "scope": "personal_local_console",
                "advice": "Private address"}

    monkeypatch.setattr(cli, "dispatch", dispatch)


@pytest.mark.parametrize(("opened", "status"), [(False, "unavailable"), (True, "requested"), (None, "not_requested")])
def test_ui_reports_manager_and_browser_separately(ready, monkeypatch, capsys, opened, status):
    calls = []
    def open_browser(url):
        calls.append(url)
        return opened

    monkeypatch.setattr(webbrowser, "open", open_browser)
    monkeypatch.setenv("RMG_UI_LAUNCHER", "1")
    monkeypatch.setattr("builtins.input", lambda label: pytest.fail("A JSON caller must never be paused"))
    args = ["--json", "ui"] + (["--no-open"] if opened is None else [])
    assert cli.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["manager_status"] == "ready" and result["browser_status"] == status
    assert result.get("browser_opened") is opened and result["scope"] == "personal_local_console"
    assert calls == ([] if opened is None else [result["url"]])


@pytest.mark.parametrize(("launcher", "tty", "paused"), [(True, True, True), (True, False, False), (False, True, False)])
def test_browser_failure_keeps_address_visible_for_copy(ready, monkeypatch, capsys, launcher, tty, paused):
    def fail(url):
        raise OSError("unavailable")

    if launcher:
        monkeypatch.setenv("RMG_UI_LAUNCHER", "1")
    else:
        monkeypatch.delenv("RMG_UI_LAUNCHER", raising=False)
    monkeypatch.setattr(webbrowser, "open", fail)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: tty)
    monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: tty)
    prompts = []
    def copy_address(prompt):
        text = capsys.readouterr().out
        assert "本机管理器已就绪" in text and "浏览器未能自动打开" in text
        assert "http://127.0.0.1:12345/ui/#token=fixture" in text.splitlines()
        prompts.append(prompt)

    monkeypatch.setattr("builtins.input", copy_address)
    assert cli.main(["ui"]) == 0
    assert bool(prompts) is paused
    if not paused:
        assert "浏览器未能自动打开" in capsys.readouterr().out


def test_manager_failure_does_not_open_browser_or_report_ready(monkeypatch, capsys):
    async def fail(args):
        raise RemoteError("daemon_start_failed", "Manager failed")

    monkeypatch.setattr(cli, "dispatch", fail)
    monkeypatch.setattr(webbrowser, "open", lambda url: pytest.fail("No console address is available"))
    assert cli.main(["ui", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "daemon_start_failed"


def test_piped_launcher_keeps_link_in_an_ascii_locale():
    code = ("from remote_mng.cli import _show_console; "
            "_show_console({'url':'http://127.0.0.1:1234/ui/#token=test'}, no_open=True, as_json=False)")
    out = subprocess.check_output([sys.executable, "-c", code], env=dict(os.environ, PYTHONIOENCODING="ascii"))
    assert "http://127.0.0.1:1234/ui/#token=test" in out.decode("utf-8").splitlines()


@pytest.fixture
def launcher(monkeypatch):
    calls = []

    async def call(method, params):
        calls.append((method, params))
        if method == "server.ui":
            return {"url": "http://127.0.0.1:12345/ui/#token=fixture", "scope": "personal_local_console"}
        if method == "server.ui.web.prepare":
            return {"port": 43741}
        if method == "server.ui.web.open":
            return {"url": params["origin"] + "/ui/#launch=fixture", "scope": "web_ide_console"}
        pytest.fail(f"Unexpected RPC {method}")

    monkeypatch.setattr(cli, "Client", lambda **options: SimpleNamespace(call=call))
    monkeypatch.setattr(cli, "_console_is_interactive", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("Unexpected Web IDE prompt"))
    monkeypatch.setattr(webbrowser, "open", lambda _: pytest.fail("Unexpected remote browser open"))
    return calls


def test_desktop_vscode_and_wsl_use_normal_launcher(launcher, monkeypatch, capsys):
    monkeypatch.setenv("TERM_PROGRAM", "vscode")
    monkeypatch.setenv("VSCODE_IPC_HOOK_CLI", "/tmp/vscode-ipc.sock")
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    monkeypatch.setenv("CODESPACES", "true")
    monkeypatch.setenv("CODESPACE_NAME", "nice-workspace")
    monkeypatch.setenv("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", "app.github.dev")
    opened = []
    monkeypatch.setattr(webbrowser, "open", opened.append)

    assert cli.main(["ui"]) == 0
    assert launcher == [("server.ui", {})]
    assert opened == ["http://127.0.0.1:12345/ui/#token=fixture"]
    assert "本机管理器已就绪" in capsys.readouterr().out


@pytest.mark.parametrize("marker", ["VSCODE_PROXY_URI", "RMG_WEB_IDE_PROXY_URI"])
def test_web_ide_guides_matching_private_origin_and_preserves_agents_link(launcher, monkeypatch, capsys, marker):
    monkeypatch.setenv(marker, "https://{{port}}.workspace.example.com")
    answers = iter(["127.0.0.1:43741", "https://other.example.com/#token=wrong", "https://other.example.com",
                    "https://43741.workspace.example.com:443/"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))

    assert cli.main(["ui", "--agents"]) == 0
    assert launcher == [("server.ui.web.prepare", {}), ("server.ui.web.open", {
        "port": 43741, "origin": "https://43741.workspace.example.com"})]
    output = capsys.readouterr().out
    assert "Ports: Focus on Ports View" in output
    assert "私有" in output and "43741" in output
    assert "你复制的是本地地址" in output and "转发不匹配" in output
    assert "token=wrong" not in output
    assert "https://43741.workspace.example.com/ui/?view=settings&section=agent-integrations#launch=fixture" in output


@pytest.mark.parametrize("args", [["--json", "ui"], ["ui", "--no-open"], ["ui"]])
def test_web_ide_noninteractive_calls_keep_local_href_without_opening(launcher, monkeypatch, capsys, args):
    monkeypatch.setenv("VSCODE_PROXY_URI", "https://{{port}}.workspace.example.com")
    if args == ["ui"]:
        monkeypatch.setattr(cli, "_console_is_interactive", lambda: False)

    assert cli.main(args) == 0
    assert launcher == [("server.ui", {})]
    output = capsys.readouterr().out
    assert "http://127.0.0.1:12345/ui/#token=fixture" in output
    assert "Ports" not in output
    if "--json" in args:
        assert json.loads(output)["browser_status"] == "not_requested"


def test_codespaces_browser_opt_in_uses_its_forwarded_domain(launcher, monkeypatch, capsys):
    monkeypatch.setenv("CODESPACES", "true")
    monkeypatch.setenv("CODESPACE_NAME", "nice-workspace")
    monkeypatch.setenv("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN", "app.github.dev")
    origin = "https://nice-workspace-43741.app.github.dev"
    monkeypatch.setattr("builtins.input", lambda _: origin)

    assert cli.main(["ui", "--web-ide"]) == 0
    assert launcher == [("server.ui.web.prepare", {}), ("server.ui.web.open", {"port": 43741, "origin": origin})]
    assert origin + "/ui/#launch=fixture" in capsys.readouterr().out


@pytest.mark.parametrize("template", ["./proxy/{{port}}/", "https://workspace.example.com/proxy/{{port}}/"])
def test_shared_origin_proxy_explains_dedicated_address_without_issuing_link(launcher, monkeypatch, capsys, template):
    monkeypatch.setenv("VSCODE_PROXY_URI", template)

    assert cli.main(["ui"]) == 1
    assert not launcher
    output = capsys.readouterr().err
    assert "独立的私有 HTTPS 转发地址" in output and "RMG_WEB_IDE_PROXY_URI" in output


def test_web_ide_can_cancel_after_seeing_port(launcher, monkeypatch, capsys):
    monkeypatch.setenv("VSCODE_PROXY_URI", "https://{{port}}.workspace.example.com")
    monkeypatch.setattr("builtins.input", lambda _: "")

    assert cli.main(["ui"]) == 1
    assert launcher == [("server.ui.web.prepare", {})]
    assert "已退出控制台打开引导" in capsys.readouterr().err

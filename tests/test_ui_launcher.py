"""The browser is optional once the local console address is available."""
import json
import os
import subprocess
import sys
import webbrowser

import pytest

from remote_mng import cli
from remote_mng.errors import RemoteError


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

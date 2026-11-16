"""Two synthetic BMC tools in the same real POSIX shell over loopback Telnet."""
# ruff: noqa: F811 -- pytest injects the imported loopback server fixture.
import shlex
import shutil

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from remote_mng.core import Manager
from remote_mng.dashboard import install_dashboard
from test_console_api import TOKEN, headers
from test_session_prepare import hi1712
from test_transports import posix_telnet_target  # noqa: F401


def install_stub(directory, name, unknown_help):
    if name == "mdbctl":
        help_text = "firmware-specific help text" if unknown_help else "Usage: help\nUsage: lsmc"
        script = f'case "$*" in help) echo {shlex.quote(help_text)};; lsmc) echo fixture-reading;; *) exit 1;; esac'
    else:
        script = 'case "$*" in -V) echo "ipmitool version 1.8.19";; "mc info") echo fixture-reading;; *) exit 1;; esac'
    path = directory / name
    path.write_text("#!/bin/sh\n" + script + "\n")
    path.chmod(0o755)


@pytest.mark.parametrize("initial,installed,unknown_help,loads,expected", [
    (("mdbctl", "ipmitool"), (), False, 0, ("verified", "verified")),
    ((), ("mdbctl", "ipmitool"), False, 1, ("verified", "verified")),
    ((), ("mdbctl",), False, 1, ("verified", "not_checked")),
    (("mdbctl", "ipmitool"), (), True, 0, ("unverified", "verified")),
], ids=["already-on-path", "both-from-profile", "only-mdbctl-available", "unrecognized-firmware-help"])
async def test_two_tools_in_one_telnet_shell(posix_telnet_target, tmp_path, monkeypatch,
                                            initial, installed, unknown_help, loads, expected):
    before = tmp_path / "initial bin"
    after = tmp_path / "profile bin"
    before.mkdir()
    after.mkdir()
    # Exclude any real ipmitool/mdbctl installed on the host. The framing
    # protocol still samples the terminal settings using the host's stty.
    (before / "stty").symlink_to(shutil.which("stty"))
    for directory, tools in ((before, initial), (after, installed)):
        for tool in tools:
            install_stub(directory, tool, unknown_help)
    counter = tmp_path / "load-count"
    counter.touch()
    profile = tmp_path / "fixture profile"
    profile.write_text(f"printf x >> {shlex.quote(str(counter))}\nexport PATH={shlex.quote(str(after))}:$PATH\n")
    monkeypatch.setattr("remote_mng.session_prepare._PROFILE", str(profile))

    manager = Manager(tmp_path / "manager")
    try:
        manager.config.put("board", posix_telnet_target)
        hi1712(manager)
        session = await manager.dispatch("session.open", {"target": "board"})
        sid = session["id"]
        owner = {"id": sid, "control_token": session["control_token"], "timeout": 5}
        shell = await manager.dispatch("session.shell.enable", {**owner, "confirm_posix": True})
        assert shell["shell"]["state"] == "ready"
        setup = await manager.dispatch("session.exec", {**owner, "request_id": "isolate",
            "command": f'export PATH={shlex.quote(str(before))}; printf "%s" "$$"'})
        pid = setup["observation"]["data"].strip()
        assert setup["state"] == "succeeded" and pid.isdigit()

        names = ["mdbctl", "ipmitool"]
        params = {**owner, "request_id": "prepare-tools", "tools": names}
        receipt = await manager.dispatch("session.prepare", params)
        assert receipt["session_id"] == sid and receipt["current"]
        assert receipt["profile_load"] == ("loaded_this_session" if loads else "not_needed")
        assert tuple(receipt["tools"][name]["startup"] for name in names) == expected
        if unknown_help:
            assert receipt["tools"]["mdbctl"]["reason"] == "unrecognized_output"
        assert receipt["state"] == ("succeeded" if expected == ("verified", "verified") else "partial")
        agent = await manager.dispatch("session.prepare.get", {"id": sid, "request_id": "prepare-tools"})
        app = web.Application()
        install_dashboard(app, manager, TOKEN, lambda: {})
        async with TestClient(TestServer(app, host="127.0.0.1")) as client:
            response = await client.get(f"/ui/api/sessions/{sid}/preparations/prepare-tools", headers=headers(client))
            assert response.status == 200
            assert (await response.json())["result"] == agent == receipt
        assert await manager.dispatch("session.prepare", params) == receipt
        assert session["control_token"] not in str(agent) and counter.read_text() == "x" * loads

        tool = "mdbctl" if expected[0] == "verified" else "ipmitool"
        command = {"mdbctl": "mdbctl lsmc", "ipmitool": "ipmitool mc info"}[tool]
        action = receipt["tools"][tool]["next_action"]
        assert action["params"]["id"] == sid
        result = await manager.dispatch(action["method"], {**owner, **action["params"], "request_id": "fixture-read",
            "command": command + ' && printf "%s" "$$"'})
        assert result["state"] == "succeeded" and result["observation"]["data"].splitlines() == ["fixture-reading", pid]
        assert counter.read_text() == "x" * loads
    finally:
        await manager.close()

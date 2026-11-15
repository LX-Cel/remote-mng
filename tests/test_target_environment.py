"""Exercise target identity, opt-in selection and conservative BMC observation."""
import asyncio
import os
import shlex
import subprocess
from unittest.mock import AsyncMock

import pytest
import telnetlib3

from remote_mng.core import Manager
from remote_mng.diagnostics import inspect_target
from remote_mng.errors import RemoteError
from remote_mng.jobs import _parse_lines
from remote_mng.target_environment import (
    SHELL_IDENTITY_PROBE, get_environment, inspect_terminal_entry, inspection_id,
    set_environment, shell_observations,
)


@pytest.fixture
async def manager(tmp_path):
    instance = Manager(tmp_path)
    instance.config.put("lab", {"host": "127.0.0.1", "protocol": "telnet", "shell": "posix"})
    yield instance
    await instance.close()


def declare(manager, profile):
    binding = manager.target_check_binding("lab")
    return set_environment(manager, "lab", profile, binding["target_generation"], binding["target_config_fingerprint"])


async def test_selection_is_local_generation_bound_and_survives_downgrade_and_restart(manager):
    old_config = manager.config.path.read_bytes()
    before = manager.target_check_binding("lab")
    selected = declare(manager, "hi1712-openubmc")["environment"]
    assert selected["profile"] == "hi1712-openubmc"
    assert selected["platform"] == {"value": "openUBMC", "source": "user"}
    assert selected["chip"] == {"value": "Hi1712", "source": "user"}
    assert selected["entry"]["value"] is None and selected["checked_at"] is None
    assert manager.config.path.read_bytes() == old_config
    # Previous binaries ignore the optional local record and need no config migration.
    restarted = Manager(manager.config.home)
    try:
        assert get_environment(restarted, "lab")["environment"] == selected
    finally:
        await restarted.close()

    manager.config.put("lab", {"host": "127.0.0.2", "protocol": "telnet", "shell": "posix"})
    assert get_environment(manager, "lab")["environment"]["profile"] == "auto"
    with pytest.raises(RemoteError, match="Refresh"):
        set_environment(manager, "lab", "ibmc-cli", before["target_generation"], before["target_config_fingerprint"])
    with pytest.raises(RemoteError) as exc:
        declare(manager, "arbitrary profile")
    assert exc.value.code == "invalid_environment_profile"


@pytest.mark.parametrize("release,version,expected", [('ubuntu', '24.04', 'Ubuntu'), ('"openEuler"', '"24.03"', 'openEuler')])
async def test_inspect_and_cached_environment_use_identical_distro_evidence(manager, monkeypatch, release, version, expected):
    monkeypatch.setattr(manager, "open_check_connection", AsyncMock(return_value=({"connected": True}, None)))
    sample = {"shell": "posix", "linux": True, "release_file": "/etc/os-release", "release_ID": release,
              "release_VERSION_ID": version, "architecture": "aarch64", "missing_tools": [], "helper_present": False}
    monkeypatch.setattr("remote_mng.diagnostics.JobClient.environment", AsyncMock(return_value={
        **sample, "environment_observations": shell_observations(sample)}))
    checked = await inspect_target(manager, "lab")
    assert checked["environment"] == get_environment(manager, "lab")["environment"]
    assert checked["environment"]["os"] == {"value": expected, "source": "/etc/os-release"}
    assert checked["environment"]["os_version"]["value"] == version.strip('"')
    assert checked["environment"]["architecture"] == {"value": "aarch64", "source": "uname_m"}
    assert checked["environment"]["profile"] == "auto" and checked["environment"]["chip"]["value"] is None
    assert checked["scope"] == "read_only_probe" and checked["job_ready"] is False
    manager.config.put("lab", {"host": "127.0.0.1", "protocol": "telnet", "shell": "unknown"})
    assert get_environment(manager, "lab")["environment"]["os"]["value"] is None


async def test_pkg_and_chip_positive_identity_conflict_and_clear_preserve_observations(manager, monkeypatch):
    sample = {"openubmc_mdbctl": "true", "openubmc_bmc_upgrade": "true", "compatible_chip": "hi1712",
              "linux": True, "release_file": "/etc/os-release", "release_ID": "openEuler"}
    monkeypatch.setattr(manager, "open_check_connection", AsyncMock(return_value=({"connected": True}, None)))
    monkeypatch.setattr("remote_mng.diagnostics.JobClient.environment", AsyncMock(return_value={
        "shell": "posix", "missing_tools": [], "environment_observations": shell_observations(sample)}))
    report = (await inspect_target(manager, "lab"))["environment"]
    assert report["profile"] == "hi1712-openubmc" and report["declared_profile"] == "auto"
    assert report["chip"] == {"value": "Hi1712", "source": "device_tree"} and report["os"]["value"] == "openEuler"
    conflict = declare(manager, "ibmc-cli")["environment"]
    assert conflict["conflict"] and conflict["profile"] == "auto"
    assert "platform" in conflict["conflicting_fields"] and conflict["platform"]["source"] == "/etc/package_info"
    assert declare(manager, "auto")["environment"] == report
    declare(manager, "ibmc-cli")
    monkeypatch.setattr(manager, "open_check_connection", AsyncMock(side_effect=RemoteError("connection_failed", "Offline")))
    offline = (await inspect_target(manager, "lab"))["environment"]
    assert offline["conflict"] and offline["platform"]["observed_at"] == report["checked_at"]
    assert offline["platform"]["value"] == "openUBMC"
    assert offline == get_environment(manager, "lab")["environment"]
    assert declare(manager, "auto")["environment"]["profile"] == "auto"


async def test_old_inspection_does_not_imply_environment_checked_and_policy_race_discards_probe(manager, monkeypatch):
    binding = manager.target_check_binding("lab")
    record = {"id": inspection_id("lab", binding["target_generation"]), "kind": "target_inspection",
              "target": "lab", **binding, "checked_at": 123.0}
    manager.store.put(record)
    assert get_environment(manager, "lab")["environment"]["checked_at"] is None
    async def change_policy(target, cfg, resources, *, need_terminal):
        declare(manager, "ibmc-cli")
        return {"connected": False}, None
    monkeypatch.setattr(manager, "open_check_connection", change_policy)
    with pytest.raises(RemoteError) as err:
        await inspect_target(manager, "lab")
    assert err.value.code == "target_binding_changed"
    assert get_environment(manager, "lab")["environment"]["checked_at"] is None


def test_release_data_is_never_evaluated_and_family_is_not_a_positive_identity():
    values = {"release_file": "/usr/lib/os-release", "release_ID": '$(unexpected)',
              "release_ID_LIKE": '"ubuntu debian"', "release_VERSION_ID": "garbage", "linux": True}
    facts = shell_observations(values)
    assert facts["os"] == {"value": "Linux", "source": "proc"}
    assert facts["os_family"]["value"] == ["ubuntu", "debian"] and "os_version" not in facts
    assert "platform" not in shell_observations({"openubmc_mdbctl": "true"})
    assert "architecture" not in shell_observations({"architecture": "arm arbitrary model"})


@pytest.mark.skipif(os.name != "posix", reason="Tests the real POSIX reader")
def test_shell_reader_prefers_etc_and_does_not_execute_os_release(tmp_path):
    etc, lib = tmp_path / "etc-release", tmp_path / "lib-release"
    inventory, chip = tmp_path / "inventory", tmp_path / "compatible"
    marker = tmp_path / "must-not-exist"
    etc.write_text(f'ID=ubuntu\nVERSION_ID="24.04"\nNOT_READ=$(touch {marker})\n')
    lib.write_text('ID="openEuler"\nVERSION_ID="24.03"\n')
    inventory.write_text("mdbctl/1.130.2@openUBMC.release/rc#hash\nbmc_upgrade/1.0@openubmc/stable#hash\n")
    chip.write_bytes(b'example,board\0hisilicon,hi1712\0')
    command = SHELL_IDENTITY_PROBE
    for fixed, file in (("/etc/os-release", etc), ("/usr/lib/os-release", lib), ("/etc/package_info", inventory),
                        ("/proc/device-tree/compatible", chip), ("/sys/firmware/devicetree/base/compatible", chip)):
        command = command.replace(fixed, shlex.quote(str(file)))
    def read():
        raw = subprocess.run(["/bin/sh", "-c", command], capture_output=True, text=True, check=True).stdout
        assert not marker.exists() and "NOT_READ" not in raw
        values = _parse_lines(raw)
        assert values["release_file"] in {str(etc), str(lib)}
        values["release_file"] = "/etc/os-release" if values["release_file"] == str(etc) else "/usr/lib/os-release"
        return shell_observations(values)
    facts = read()
    assert facts["os"]["value"] == "Ubuntu" and facts["chip"]["value"] == "Hi1712"
    assert facts["platform"]["value"] == "openUBMC"
    etc.unlink()
    assert read()["os"] == {"value": "openEuler", "source": "/usr/lib/os-release"}


@pytest.mark.parametrize("prompt", ["Password: ", "CTP> ", "root@host:# ", "prior iBMC:/>\nPassword: "])
async def test_unknown_or_nested_prompt_never_receives_a_version_command(prompt):
    class Terminal:
        login_tail = prompt
        read = AsyncMock(return_value="")
        write = AsyncMock()

    terminal = Terminal()
    fields, _ = await inspect_terminal_entry(terminal, 1)
    assert fields == {}
    terminal.write.assert_not_awaited()


@pytest.mark.parametrize("shell_mode,product,expected", [
    ("unknown", "Huawei iBMC", "iBMC"), ("auto", "Huawei iBMC", "iBMC"), ("auto", "TaiShan server", None)])
async def test_bmc_cli_independent_loopback_version_query_only(manager, shell_mode, product, expected):
    received = []
    done = asyncio.Event()
    async def shell(reader, writer):
        try:
            writer.write("iBMC:/>")
            await writer.drain()
            command = (await reader.readline()).strip()
            received.append(command)
            if command == "ipmcget -d version":
                writer.write(f"ipmcget -d version\r\nProduct Name: {product}\r\n"
                             "IPMC CPU: Hi1710\r\nActive iBMC Version: (U1)2.76\r\niBMC:/>")
                await writer.drain()
        finally:
            writer.close()
            done.set()
    server = await telnetlib3.create_server(host="127.0.0.1", port=0, shell=shell, connect_maxwait=0.1)
    try:
        manager.config.put("lab", {"protocol": "telnet", "host": "127.0.0.1",
                                   "port": server.sockets[0].getsockname()[1], "shell": shell_mode})
        result = await inspect_target(manager, "lab")
        await asyncio.wait_for(done.wait(), 2)
        env = result["environment"]
        assert received == ["ipmcget -d version"]
        assert env["firmware"]["value"] == "(U1)2.76" and env["chip"]["value"] == "Hi1710"
        assert env["entry"]["value"] == "management_cli" and env["platform"]["value"] == expected
        assert env["profile"] == ("ibmc-cli" if expected else "auto")
        assert get_environment(manager, "lab")["environment"] == env
        assert next(check["state"] for check in result["checks"] if check["name"] == "posix_shell") == "not_checked"
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.parametrize("prompt,expect_shell", [
    ("root@ubuntu:~# ", True), ("linuxhost% ", True), ("CTP> ", False), ("Password: ", False), ("% ", False)])
async def test_auto_inspection_routes_current_loopback_prompt_before_helper(manager, monkeypatch, prompt, expect_shell):
    received = []
    done = asyncio.Event()
    async def shell(reader, writer):
        try:
            writer.write(prompt)
            await writer.drain()
            if line := await reader.readline():
                received.append(line)
        finally:
            writer.close()
            done.set()
    probe = AsyncMock(return_value={"shell": "posix", "missing_tools": [],
        "environment_observations": shell_observations({"linux": True})})
    monkeypatch.setattr("remote_mng.diagnostics.JobClient.environment", probe)
    server = await telnetlib3.create_server(host="127.0.0.1", port=0, shell=shell, connect_maxwait=0.05)
    try:
        manager.config.put("lab", {"protocol": "telnet", "host": "127.0.0.1", "port": server.sockets[0].getsockname()[1]})
        result = await inspect_target(manager, "lab")
        await asyncio.wait_for(done.wait(), 2)
        assert probe.await_count == int(expect_shell)
        assert result["environment"]["entry"]["value"] == ("posix" if expect_shell else None)
        assert received == []
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.parametrize("prompt", ["iBMC:/-> ", "openUBMC:/>", "CTP> ", "mdbctl help\n% "])
async def test_auto_command_rechecks_fresh_channel_and_never_writes_to_recognized_menu(prompt):
    from remote_mng.transports import _confirm_terminal_shell
    class Terminal:
        login_tail = prompt
        login_ready = True
        write = AsyncMock()
    with pytest.raises(RemoteError) as exc:
        await _confirm_terminal_shell(Terminal(), 0.2)
    assert exc.value.code == "shell_not_confirmed"
    Terminal.write.assert_not_awaited()

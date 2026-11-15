"""User connections enroll the exact observed device and transport route."""
# ruff: noqa: F811 -- shared pytest fixtures are injected by name.
import asyncio

import asyncssh
import pytest

from remote_mng import transports
from remote_mng.core import Manager
from remote_mng.errors import RemoteError
from test_core import finished
from test_diagnostic_ssh import server
from test_transports import ssh_target, telnet_target  # noqa: F401


@pytest.mark.parametrize("operation", ["test", "session", "exec", "upload", "download", "list"])
async def test_success_on_actual_route_is_recorded_even_when_the_command_exits_seven(operation, ssh_target, tmp_path):
    cfg, root = ssh_target
    manager = Manager(tmp_path / "home")
    manager.config.put("board", {**cfg, "transfer": {"username": "files"}})
    try:
        assert not manager.monitoring.status("board")["summary"]["enrolled"]
        if operation == "test":
            assert (await manager.dispatch("target.check", {"target": "board"}))["connected"]
        elif operation == "session":
            opened = await manager.session_open("board", controller="developer:browser_fixture_01", lease_seconds=30)
            assert manager.monitoring.status("board")["summary"]["local_sessions"] == 1
            await manager.session_close(opened["id"], opened["control_token"])
        elif operation == "exec":
            op = await manager.exec_start("board", "check-result")
            assert (await finished(manager, op["id"]))["result"]["exit_code"] == 7
        elif operation == "list":
            await manager.file_list("board")
        else:
            local = tmp_path / "payload"
            (local if operation == "upload" else root / "remote").write_bytes(b"fixture")
            op = await manager.transfer_start("board", str(local), "/remote", direction=operation)
            assert (await finished(manager, op["id"]))["state"] == "succeeded"
        summary = manager.monitoring.status("board")["summary"]
        channel = "file" if operation in ("list", "upload", "download") else "terminal"
        assert summary["enrolled"] and summary["channel"] == channel and summary["last_confirmed_at"]
        assert summary["system_logins"] is None
        await manager.close()
        manager = Manager(tmp_path / "home")
        assert manager.monitoring.status("board")["summary"]["channel"] == channel
    finally:
        await manager.close()


async def test_helper_and_full_inspection_only_observe_the_successful_channels(tmp_path):
    async with server(tmp_path, "board") as endpoint:
        manager = Manager(tmp_path / "home")
        manager.config.put("board", {**endpoint.config, "transfer": {"username": "files"}})
        try:
            await manager.jobs("board").inspect()
            assert manager.monitoring.status("board")["summary"]["channel"] == "terminal"
            endpoint.users.clear()
            report = await manager.target_inspect("board")
            assert report["connection"]["connected"] and report["job_ready"]
            assert endpoint.users == ["terminal", "files"]
            routes = manager.monitoring.evidence.routes(report["target_generation"])
            assert sorted(routes) == ["file", "terminal"]
        finally:
            await manager.close()


async def test_telnet_only_reports_a_completed_configured_login(telnet_target, tmp_path):
    manager = Manager(tmp_path / "home")
    try:
        manager.config.put("bad", {**telnet_target, "login_steps": [{"expect": "never shown", "timeout": .1}]})
        with pytest.raises(RemoteError):
            await manager.target_check("bad")
        assert not manager.monitoring.status("bad")["summary"]["enrolled"]
        manager.config.put("good", telnet_target)
        await manager.target_check("good")
        assert manager.monitoring.status("good")["summary"]["channel"] == "terminal"
    finally:
        await manager.close()


async def test_dead_owner_or_observation_failure_cannot_corrupt_a_connection(ssh_target, tmp_path, monkeypatch):
    cfg, _ = ssh_target
    manager = Manager(tmp_path / "home")
    try:
        manager.config.put("board", cfg)
        old_target = manager.connection_target("board", "exec")
        manager.config.put("board", {**cfg, "username": "replacement"})
        result = await transports.run_command(old_target, "check-result")
        assert result["exit_code"] == 7 and not manager.monitoring.status("board")["summary"]["enrolled"]

        def unavailable(*args):
            raise RuntimeError("local storage unavailable")

        monkeypatch.setattr(manager.monitoring, "connected", unavailable)
        assert (await manager.target_check("board"))["connected"]
        assert not manager.monitoring.status("board")["summary"]["enrolled"]
    finally:
        await manager.close()


async def test_key_probe_and_unavailable_file_subsystem_do_not_enroll(ssh_target, tmp_path, monkeypatch):
    cfg, _ = ssh_target
    manager = Manager(tmp_path / "home")
    try:
        manager.config.put("board", cfg)
        probe = await manager.console.call("hostkey.probe", {"name": "board"})
        assert probe["fingerprint"] and not manager.monitoring.status("board")["summary"]["enrolled"]

        async def unavailable(self):
            raise OSError("fixture has no SFTP subsystem")

        monkeypatch.setattr(asyncssh.SSHClientConnection, "start_sftp_client", unavailable)
        with pytest.raises(RemoteError):
            await manager.file_list("board")
        assert not manager.monitoring.status("board")["summary"]["enrolled"]
    finally:
        await manager.close()


@pytest.mark.parametrize("channel", ["terminal", "file"])
async def test_changing_only_helper_storage_preserves_monitoring_but_not_freshness(ssh_target, tmp_path, channel):
    cfg, _ = ssh_target
    manager = Manager(tmp_path / "home")
    try:
        manager.config.put("board", cfg)
        connect = manager.file_list if channel == "file" else manager.target_check
        await connect("board")
        monitor = manager.monitoring
        monitor.configure("board", {"interval": 45, "watch_paths": ["/example"]})
        original = monitor.status("board")
        assert original["summary"]["last_confirmed_at"]
        for directory in ("/opt/board-helper", cfg.get("helper_dir", "~/.local/share/remote-mng")):
            manager.config.put("board", {**cfg, "helper_dir": directory})
            current = monitor.status("board")
            assert current["target_generation"] != original["target_generation"]
            assert current["settings"] == original["settings"]
            assert current["summary"]["enrolled"] and current["summary"]["channel"] == channel
            assert current["summary"]["last_confirmed_at"] is None and not current["snapshot"]
        await connect("board")
        assert monitor.status("board")["summary"]["last_confirmed_at"]
        manager.config.put("board", {**cfg, "username": "another-account"})
        assert not monitor.status("board")["summary"]["enrolled"]
    finally:
        await manager.close()


@pytest.mark.parametrize("reviewed", [True, False])
async def test_delete_cancels_an_inflight_sample_without_blocking_or_reusing_its_generation(
        ssh_target, tmp_path, monkeypatch, reviewed):
    cfg, _ = ssh_target
    manager = Manager(tmp_path / "home")
    entered, drained = asyncio.Event(), asyncio.Event()

    async def slow_read(target, command, timeout):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            drained.set()

    try:
        manager.config.put("board", cfg)
        await manager.target_check("board")
        monkeypatch.setattr(transports, "run_command", slow_read)
        sample = asyncio.create_task(manager.monitoring.refresh("board"))
        await asyncio.wait_for(entered.wait(), 2)
        if reviewed:
            plan = await manager.target_remove("board", dry_run=True)
            assert plan["can_delete"] and not plan["blockers"]
            await manager.target_remove("board", expected_revision=plan["revision"], plan_id=plan["plan_id"])
            assert drained.is_set()
        else:
            manager.config.remove("board")
        with pytest.raises(RemoteError) as stopped:
            await sample
        assert stopped.value.code == "target_binding_changed"
        assert drained.is_set()
        manager.config.put("board", cfg)
        assert not manager.monitoring.status("board")["summary"]["enrolled"]
    finally:
        await manager.close()

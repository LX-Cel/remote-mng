"""Real loopback protocol tests; simulated observations never run device commands."""
import asyncio

import asyncssh
import pytest

from remote_mng.core import Manager
from remote_mng.monitor_simulator import MonitorSimulator


@pytest.mark.parametrize("target", ["observe-ssh", "observe-telnet"])
async def test_protocol_change_recovery_and_persisted_history(tmp_path, target):
    simulator = await MonitorSimulator(tmp_path / "sim").start()
    manager = Manager(tmp_path / "home")
    try:
        manager.config.put(target, simulator.targets[target])
        service = manager.monitoring
        service.configure(target, {"watch_paths": ["/etc/hostname"], "log_paths": ["/var/log/operation.log"]})
        assert service.status(target)["snapshot"] == {} and simulator.samples == 0
        first = await service.refresh(target)
        assert first["snapshot"]["state"] == "online", first
        assert first["snapshot"]["sessions"]["count"] == 2
        simulator.revision = 1
        simulator.session_data = "root pts/2 2026-10-31 11:00 (192.0.2.12)"
        second = await service.refresh(target)
        assert second["snapshot"]["metrics"]["cpu_percent"] == 10.0
        events = service.events(target)["events"]
        assert any(e["kind"] == "environment" for e in events)
        assert sum(e["kind"] == "session" for e in events) == 3
        assert any("revision=1" in e["title"] for e in events)
        ids = [e["id"] for e in events]
        await manager.close()
        manager = Manager(tmp_path / "home")
        assert [e["id"] for e in manager.monitoring.events(target)["events"]] == ids
        await simulator.close()
        failed = await manager.monitoring.refresh(target)
        assert failed["stale"] and failed["snapshot"]["state"] == "unreachable"
        assert "metrics" not in failed["snapshot"]
    finally:
        await manager.close()
        await simulator.close()


async def test_scheduler_starts_after_success_survives_restart_and_stops_on_deletion(tmp_path):
    simulator = await MonitorSimulator(tmp_path / "sim").start()
    manager = Manager(tmp_path / "home")
    try:
        manager.config.put("observe-ssh", simulator.targets["observe-ssh"])
        manager.monitoring.start()
        await asyncio.sleep(1.1)
        assert simulator.samples == 0
        result = await manager.target_check("observe-ssh")
        assert result["connected"]
        await manager.close()
        manager = Manager(tmp_path / "home")
        assert manager.monitoring.status("observe-ssh")["summary"]["enrolled"]
        manager.monitoring.start()
        async with asyncio.timeout(6):
            while not simulator.samples:
                await asyncio.sleep(.05)
        async with asyncio.timeout(6):
            while manager.monitoring.status("observe-ssh")["collecting"]:
                await asyncio.sleep(.05)
        manager.config.remove("observe-ssh")
        count = simulator.samples
        await asyncio.sleep(1.1)
        assert count == simulator.samples
        manager.config.put("observe-ssh", simulator.targets["observe-ssh"])
        assert manager.monitoring.status("observe-ssh")["summary"]["state"] == "never_connected"
    finally:
        await manager.close()
        await simulator.close()


async def test_authenticated_ssh_entry_without_exec_stays_online(tmp_path):
    logins = []

    class NoShell(asyncssh.SSHServer):
        def begin_auth(self, username):
            logins.append(username)
            return False

    key = asyncssh.generate_private_key("ssh-ed25519")
    server = await asyncssh.create_server(NoShell, "127.0.0.1", 0, server_host_keys=[key])
    manager = Manager(tmp_path / "home")
    try:
        port = server.get_port()
        known = tmp_path / "known_hosts"
        known.write_text(f"[127.0.0.1]:{port} " + key.export_public_key().decode())
        manager.config.put("menu", {"host": "127.0.0.1", "port": port, "shell": "posix", "username": "fixture",
                                    "known_hosts": str(known), "ssh_config": [], "client_keys": []})
        result = await manager.monitoring.refresh("menu")
        assert result["summary"]["enrolled"] and result["summary"]["state"] == "online"
        assert result["snapshot"]["metrics_unavailable"] and result["summary"]["system_logins"] is None
        assert logins == ["fixture"]
    finally:
        await manager.close()
        server.close()
        await server.wait_closed()

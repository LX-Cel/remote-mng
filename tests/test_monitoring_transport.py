"""Real loopback protocol tests; simulated observations never run device commands."""
import asyncio
import json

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


async def test_scheduler_runs_only_opted_in_and_stops(tmp_path):
    simulator = await MonitorSimulator(tmp_path / "sim").start()
    manager = Manager(tmp_path / "home")
    try:
        manager.config.put("observe-ssh", simulator.targets["observe-ssh"])
        manager.monitoring.start()
        await asyncio.sleep(1.1)
        assert simulator.samples == 0
        manager.monitoring.configure("observe-ssh", {"enabled": True, "interval": 5})
        async with asyncio.timeout(6):
            while not simulator.samples:
                await asyncio.sleep(.05)
        async with asyncio.timeout(6):
            while manager.monitoring.status("observe-ssh")["collecting"]:
                await asyncio.sleep(.05)
        manager.monitoring.configure("observe-ssh", {"enabled": False})
        count = simulator.samples
        await asyncio.sleep(1.1)
        assert count == simulator.samples
        assert "192.0.2.10" in json.dumps(manager.monitoring.status("observe-ssh"))
    finally:
        await manager.close()
        await simulator.close()

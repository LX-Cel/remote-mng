"""CLI + console acceptance against owned SSH/Telnet observation simulators."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time

from remote_mng.config import atomic_json
from remote_mng.monitor_simulator import MonitorSimulator
from remote_mng.runtime import command_prefix
from smoke_device_usability_release import PrivateManager, require


async def smoke(options):
    base = options.workdir.resolve() if options.workdir else Path(tempfile.mkdtemp(prefix="rmg-monitor-"))
    base.mkdir(parents=True, exist_ok=True)
    prefix = [str(options.binary.resolve())] if options.binary else command_prefix()
    manager = PrivateManager(base, prefix, bool(options.binary))
    simulator = MonitorSimulator(base / "simulator")
    result = {"state": "failed", "version": options.expected_version, "checks": [], "real_targets": False,
              "default_install_changed": False, "platform": ("windows" if os.name == "nt" else "linux") + "-x86_64"}
    try:
        await simulator.start()
        atomic_json(manager.home / "config.json", {"targets": simulator.targets})
        await manager.start()
        async with manager.http.get(manager.origin + "/ui/monitor.js") as response:
            require(response.status == 200 and "window.rmgMonitor" in await response.text(), "Console monitoring script is not served")
        runtime = await manager.run_binary("runtime-info")
        require(runtime["version"] == options.expected_version, "Unexpected version")
        require(runtime["resources"].get("monitor-v1.sh") and runtime["resources"].get("dashboard/monitor.js"), "Monitoring resources missing")
        for name in simulator.targets:
            status = await manager.run_binary("monitor", "status", name)
            require(status["snapshot"] == {} and simulator.samples == 0, "Read-only status connected implicitly")
        result["checks"].append("local_reads_do_not_connect")
        for name in simulator.targets:
            result0 = await manager.run_binary("monitor", "refresh", name)
            require(result0["snapshot"]["state"] == "online" and result0["snapshot"]["sessions"]["count"] == 2, "Protocol sampling failed")
        result["checks"].append("ssh_and_passwordless_telnet_sources")
        async def api(name, action="", body=None):
            url = manager.origin + "/ui/api/targets/" + name + "/monitor" + ("/" + action if action else "")
            async with manager.http.request("POST" if body is not None else "GET", url, **({"json": body} if body is not None else {})) as response:
                payload = await response.json()
                require(response.status == 200 and payload.get("ok"), "Monitor console API failed")
                return payload["result"]
        simulator.revision += 1
        simulator.session_data = "root pts/7 2026-10-31 11:00 (192.0.2.77)"
        await api("observe-ssh", "refresh", {})
        events = await api("observe-ssh", "events")
        require(any(e["kind"] == "environment" for e in events["events"]), "Missing file change")
        require(any(e["kind"] == "session" for e in events["events"]), "Missing login change")
        result["checks"].append("console_change_log_timeline")
        await manager.stop()
        await manager.start()
        persisted = await manager.run_binary("monitor", "events", "observe-ssh")
        require(persisted["events"] == events["events"], "History lost across restart")
        result["checks"].append("timeline_survives_manager_restart")
        await manager.run_binary("monitor", "start", "observe-ssh", "--interval", "5")
        count = simulator.samples
        async with asyncio.timeout(12):
            while simulator.samples == count:
                await asyncio.sleep(.2)
        await manager.run_binary("monitor", "stop", "observe-ssh")
        result["checks"].append("background_opt_in_and_stop")
        if options.hold:
            simulator.auto_changes = True
            await manager.run_binary("monitor", "start", "observe-ssh", "--interval", "5")
            atomic_json(base / "private-ui.json", await manager.rpc("server.ui"))
            print(json.dumps({"ready": True, "private_ui_file": str(base / "private-ui.json")}), flush=True)
            deadline = time.monotonic() + 1800
            while not (base / "STOP").exists() and time.monotonic() < deadline:
                await asyncio.sleep(.25)
        result["state"] = "passed"
    finally:
        await manager.stop()
        await simulator.close()
        result["cleanup"] = {"manager_stopped": manager.daemon.returncode is not None, "simulator_connections": len(simulator.connections), "simulator_tasks": len(simulator.tasks)}
        if options.binary:
            result["binary_sha256"] = hashlib.sha256(options.binary.read_bytes()).hexdigest()
        options.output.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(options.output, result)
    print(json.dumps({"state": result["state"], "checks": len(result["checks"])}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--expected-version", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workdir", type=Path)
    parser.add_argument("--hold", action="store_true")
    asyncio.run(smoke(parser.parse_args()))

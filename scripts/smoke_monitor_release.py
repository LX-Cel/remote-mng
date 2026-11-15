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
        async def api(name, action="", body=None):
            url = manager.origin + "/ui/api/targets/" + name + "/monitor" + ("/" + action if action else "")
            async with manager.http.request("POST" if body is not None else "GET", url, **({"json": body} if body is not None else {})) as response:
                payload = await response.json()
                require(response.status == 200 and payload.get("ok"), "Monitor console API failed")
                return payload["result"]

        async def observed(name, predicate):
            async with asyncio.timeout(30):
                while True:
                    status = await api(name)
                    if predicate(status):
                        return status
                    await asyncio.sleep(.2)

        for name in simulator.targets:
            await manager.run_binary("monitor", "configure", name, "--interval", "5")
        await manager.run_binary("target", "check", "observe-ssh")
        async with manager.http.post(manager.origin + "/ui/api/targets/observe-telnet/connection-test", json={}) as response:
            require(response.status == 200 and (await response.json())["result"]["connected"], "Console Telnet login failed")
        for name in simulator.targets:
            status = await observed(name, lambda s: s["summary"]["system_logins"] == 2)
            summary = status["summary"]
            require(summary["enrolled"] and summary["state"] == "online" and summary["last_confirmed_at"], "Automatic monitoring failed")
            require(summary["local_sessions"] == 0 and not summary["alerts"], "Occupancy or resource alerts incorrectly combined")
            require(not status["snapshot"]["files"] and not status["snapshot"]["log_sources"], "Unexpected default file tracking")
        result["checks"].append("cli_and_console_start_background_monitoring")
        await manager.run_binary("monitor", "start", "observe-ssh", "--watch", "/etc/hostname", "--log", "/var/log/operation.log")
        await observed("observe-ssh", lambda s: bool(s["snapshot"].get("files")))
        simulator.revision += 1
        simulator.session_data = "root pts/7 2026-10-31 11:00 (192.0.2.77)"
        await observed("observe-ssh", lambda s: s["summary"]["system_logins"] == 1)
        events = await api("observe-ssh", "events")
        require(any(e["kind"] == "environment" for e in events["events"]), "Missing file change")
        require(any(e["kind"] == "session" for e in events["events"]), "Missing login change")
        result["checks"].append("console_change_log_timeline")
        await manager.stop()
        await manager.start()
        persisted = await manager.run_binary("monitor", "events", "observe-ssh")
        require({e["id"] for e in events["events"]} <= {e["id"] for e in persisted["events"]}, "History lost across restart")
        await manager.run_binary("monitor", "stop", "observe-ssh")
        after_restart = await api("observe-ssh")
        observed_at = after_restart["snapshot"].get("observed_at", 0)
        await observed("observe-ssh", lambda s: s["summary"]["enrolled"] and s["snapshot"].get("observed_at", 0) > observed_at
                       and not s["snapshot"].get("log_sources") and not s["snapshot"].get("files"))
        result["checks"].append("basic_monitor_survives_restart_and_optional_tracking_stop")
        if options.hold:
            simulator.auto_changes = True
            await manager.run_binary("monitor", "start", "observe-ssh", "--interval", "5")
            atomic_json(base / "private-ui.json", await manager.rpc("server.ui"))
            print(json.dumps({"ready": True, "private_ui_file": str(base / "private-ui.json")}), flush=True)
            deadline = time.monotonic() + 1800
            while not (base / "STOP").exists() and time.monotonic() < deadline:
                await asyncio.sleep(.25)
        await manager.run_binary("target", "remove", "observe-ssh")
        await manager.rpc("target.put", {"name": "observe-ssh", "config": simulator.targets["observe-ssh"]})
        replacement = await api("observe-ssh")
        require(not replacement["summary"]["enrolled"] and not replacement["summary"]["last_confirmed_at"],
                "Replacement inherited a deleted device observation")
        result["checks"].append("deletion_clears_enrollment")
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
    parser.add_argument("--build-result", type=Path)
    parser.add_argument("--expected-version")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--workdir", type=Path)
    parser.add_argument("--hold", action="store_true")
    options = parser.parse_args()
    if options.build_result:
        directory = options.build_result.resolve().parent
        metadata = json.loads(options.build_result.read_text(encoding="utf-8"))
        options.binary = directory / "onedir/rmg" / ("rmg.exe" if os.name == "nt" else "rmg")
        options.expected_version = metadata["version"]
        options.output = directory / "monitor-release-smoke-result.json"
    if not options.expected_version or not options.output:
        parser.error("Provide --build-result or both --expected-version and --output")
    asyncio.run(smoke(options))

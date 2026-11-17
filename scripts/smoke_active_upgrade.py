"""Upgrade real frozen releases with live loopback sessions and local work."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile

from smoke_manager import start_manager
from remote_mng import updates
from remote_mng.client import Client
from remote_mng.config import atomic_json
from remote_mng.distribution import MANIFEST
from remote_mng.runtime import subprocess_environment
from remote_mng.testing_simulator import CTPSimulator
from remote_mng.update_ownership import process_stamp


async def exercise(build, previous, binary, checks, *, expect_process_block=False):
    with tempfile.TemporaryDirectory(prefix="rmg active 中文 ' ") as temporary:
        base = Path(temporary)
        home, root, claude, profile = (base / name for name in ("state", "program", "Claude", "profile"))
        profile.mkdir()
        project = base / "local project"
        project.mkdir()
        env = subprocess_environment(independent=True)
        env.update(RMG_HOME=str(home), CLAUDE_CONFIG_DIR=str(claude), HOME=str(profile), USERPROFILE=str(profile),
                   LOCALAPPDATA=str(profile / "Local"), APPDATA=str(profile / "Roaming"),
                   XDG_CONFIG_HOME=str(profile / ".config"))
        if os.name == "nt":
            system = Path(os.environ["SystemRoot"]) / "System32"
            env["PATH"] = str(system) + os.pathsep + str(system / "WindowsPowerShell/v1.0")
        else:
            env["PATH"] = "/usr/bin:/bin"
        env["RMG_RELEASE_TRANSPORT"] = "offline-smoke-forbids-release-transport"
        env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1,localhost,::1"
        env["UV_OFFLINE"] = "1"
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            env[name] = "http://127.0.0.1:1"

        async def cli(*args):
            result = await asyncio.to_thread(subprocess.run,
                [str(binary), "--json", "--home", str(home), *map(str, args)], cwd=base, env=env,
                capture_output=True, stdin=subprocess.DEVNULL, timeout=240,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            try:
                data = json.loads(result.stdout)
            except ValueError:
                raise AssertionError(f"Bundled command {args[:2]} returned no JSON ({result.returncode})") from None
            return result.returncode, data

        async def install():
            return await cli("bootstrap", build["artifact"], "--sha256", build["sha256"],
                "--repository", "LX-Cel/remote-mng", "--tag", "v" + build["version"], "--preview", "--offline",
                "--install-dir", root, "--claude-dir", claude)

        simulator = await CTPSimulator(base / "simulator").start()
        terminals = await CTPSimulator(base / "terminals").start()
        manager = None
        client = Client(home, autostart=False)
        try:
            document = simulator.document()
            document["targets"]["sim-plain"] = dict(terminals.document()["targets"]["sim-telnet"])
            document["targets"]["plain-ssh"] = dict(terminals.document()["targets"]["sim-ssh"])
            document["targets"]["plain-telnet"] = dict(terminals.document()["targets"]["sim-telnet"])
            # An old test without a cancellation contract must not prevent upgrade
            # or be reported as known complete after its local connection closes.
            definition = document["testing"]["definitions"]["sim-prbs"]
            definition.pop("cancel_command")
            definition.pop("cancel_pattern")
            home.mkdir(exist_ok=True)
            atomic_json(home / "config.json", document)
            code, result = await cli("distribution", "install", previous["artifact"], "--sha256", previous["sha256"],
                                     "--install-dir", root, "--claude-dir", claude)
            assert code == 0, result
            executable = "rmg.exe" if os.name == "nt" else "rmg"
            manager = await start_manager(root / "versions" / previous["version"] / executable, home, base, env)
            info = client.info()
            old_stamp = process_stamp(info["pid"])

            async def rpc(method, params=None):
                return await client.request(client.info(), method, params or {}, timeout=20)

            sessions = [await rpc("session.open", {"target": target}) for target in ("plain-ssh", "plain-telnet")]
            params = {"target": "sim-ssh", "test": "sim-prbs", "parameters": {"duration": 300, "mode": "async", "outcome": "pass"}}
            preview = await rpc("test.preflight", params)
            run = await rpc("test.run", {**params, "request_id": "active-upgrade-test", "expected_revision": preview["revision"]})
            for _ in range(100):
                if simulator.starts:
                    break
                await asyncio.sleep(0.1)
            assert simulator.starts, "The old manager never dispatched its interactive test"
            marker = project / "child.pid"
            source = f"import os,time;from pathlib import Path;Path({str(marker)!r}).write_text(str(os.getpid()));time.sleep(300)"
            script = project / "wait.py"
            script.write_text(source, encoding="utf-8")
            if os.name == "nt":
                command = "& '" + str(Path(sys.executable)).replace("'", "''") + "' '" + str(script).replace("'", "''") + "'"
            else:
                command = shlex.quote(sys.executable) + " " + shlex.quote(str(script))
            workflow = await rpc("workflow.save", {"request_id": "active-upgrade-workflow", "definition": {
                "format": "remote-mng.workflow", "version": 1, "name": "Active local command", "description": "",
                "roles": [{"key": "project", "label": "Project", "kind": "workspace"}], "requires": [],
                "steps": [{"id": "wait", "label": "Wait", "kind": "local", "role": "project", "action": command,
                           "needs": [], "when": "success"}]}})
            bound = await rpc("workflow.bind", {"id": workflow["id"], "revision": workflow["revision"], "bindings": {"project": str(project)}})
            local = await rpc("workflow.run", {"id": workflow["id"], "revision": bound["revision"], "request_id": "start"})
            for _ in range(100):
                if marker.exists():
                    break
                await asyncio.sleep(0.1)
            assert marker.exists(), "The old local workflow never started"
            child_pid = int(marker.read_text())
            child_stamp = process_stamp(child_pid)
            code, result = await install()
            if code and expect_process_block:
                blockers = result.get("blockers", result.get("error", {}).get("details", {}).get("blockers", []))
                assert any(item["code"] == "independent_process_unavailable" for item in blockers), result
                assert process_stamp(info["pid"]) == old_stamp and process_stamp(child_pid) == child_stamp
                assert (root / "current-version").read_text().strip() == previous["version"]
                checks.append("hosted_process_restriction_preserves_active_previous_release")
                return {"state": "passed_blocked_safely", "support_scope": {
                    "active_upgrade": "blocked_before_shutdown_or_mutation",
                    "previous_manager_and_local_work": "preserved",
                    "same_version_reinstall_and_repair": "not_exercised"}}
            assert code == 0 and result["state"] == "succeeded", result
            assert not updates._is_running(info["pid"]) or process_stamp(info["pid"]) != old_stamp
            assert not updates._is_running(child_pid) or process_stamp(child_pid) != child_stamp, "A local workflow child survived the update"
            assert result["shutdown"]["state"] == "completed"
            for session in sessions:
                status = await rpc("session.get", {"id": session["id"]})
                assert status["state"] == "closed" and status["disconnect"]["code"] == "update_shutdown", status
            test = await rpc("test.get", {"id": run["id"]})
            assert test["state"] == "needs_attention" and test["verdict"] == "unknown", test
            workflow = await rpc("workflow.status", {"run_id": local["id"]})
            assert workflow["state"] in {"unknown", "stopped"}, workflow
            assert (await rpc("server.status"))["version"] == build["version"]
            checks.extend(["previous_release_active_ssh_telnet_upgrade", "legacy_uncancellable_test_preserves_unknown_result",
                           "owned_local_workflow_descendants_terminated", "shared_session_disconnect_update_reason"])
            assert len(simulator.starts) == 1, "The upgrade replayed an already dispatched test"
            current = await rpc("session.open", {"target": "sim-plain"})
            stable_pid = client.info()["pid"]
            code, repeated = await install()
            assert code == 0 and repeated["action"] == "unchanged", repeated
            assert client.info()["pid"] == stable_pid and (await rpc("session.get", {"id": current["id"]}))["state"] == "open"
            checks.append("healthy_identical_reinstall_preserves_live_connection")
            installed = root / "versions" / build["version"]
            manifest = json.loads((installed / MANIFEST).read_text())
            # Damage only a packaged text resource; the live manager and Python
            # runtime remain functional so this tests native shutdown and repair.
            resource = next(name for name in manifest["files"] if name.endswith("assets/dashboard/update.js"))
            (installed / resource).write_bytes(b"damaged optional resource")
            code, repaired = await install()
            assert code == 0 and repaired["action"] == "repaired" and repaired["state"] == "succeeded", repaired
            assert client.info()["pid"] != stable_pid
            assert hashlib.sha256((installed / resource).read_bytes()).hexdigest() == manifest["files"][resource]
            assert (await rpc("session.get", {"id": current["id"]}))["disconnect"]["code"] == "update_shutdown"
            assert (await cli("skill", "status", "--claude-dir", claude))[1]["package_version"] == build["version"]
            checks.append("damaged_identical_reinstall_native_shutdown_and_repair")
            return {"state": "passed", "support_scope": {"active_upgrade": "passed",
                    "same_version_reinstall_and_repair": "passed"}}
        finally:
            if client.info():
                plan = {"id": uuid.uuid4().hex, "action": "update", "installation": {"kind": "standalone"},
                        "current_version": previous["version"], "target_version": build["version"], "install_dir": str(root)}
                record = updates.foreground_record(plan["id"], plan)
                updates._directory(home, create=True)
                await updates._stop_for_update(home, record)
            if manager:
                await asyncio.to_thread(manager.wait, 15)
            await simulator.close()
            await terminals.close()


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-result", type=Path, required=True)
    parser.add_argument("--previous-build-result", type=Path, required=True)
    parser.add_argument("--expect-process-block", action="store_true")
    args = parser.parse_args()
    build, previous = [json.loads(path.read_text(encoding="utf-8")) for path in (args.build_result, args.previous_build_result)]
    for item in (build, previous):
        assert hashlib.sha256(Path(item["artifact"]).read_bytes()).hexdigest() == item["sha256"]
    assert build["platform"] == previous["platform"] and build["version"] != previous["version"]
    binary = args.build_result.resolve().parent / "onedir/rmg" / ("rmg.exe" if os.name == "nt" else "rmg")
    with zipfile.ZipFile(build["artifact"]) as archive:
        manifest = json.loads(archive.read(MANIFEST))
    for name, digest in manifest["files"].items():
        assert hashlib.sha256((binary.parent / name).read_bytes()).hexdigest() == digest
    result = {"state": "failed", "version": build["version"], "previous_version": previous["version"],
              "platform": build["platform"], "artifact_sha256": build["sha256"], "checks": [], "real_targets": False}
    started = time.monotonic()
    try:
        result.update(await exercise(build, previous, binary, result["checks"], expect_process_block=args.expect_process_block))
    finally:
        result["seconds"] = round(time.monotonic() - started, 2)
        atomic_json(args.build_result.parent / "active-upgrade-smoke-result.json", result)
    print(json.dumps(result))


if __name__ == "__main__":
    asyncio.run(main())

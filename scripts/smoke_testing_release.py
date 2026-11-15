"""Exercise bundled interactive testing through independent frozen CLI processes.

All SSH/Telnet endpoints, credentials, state and reports live in a new temporary
directory. The source Client is used only to stop this smoke's private daemon.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

from remote_mng.client import Client
from smoke_manager import foreground_mode, start_manager

from remote_mng.runtime import subprocess_environment, wait_process_exit


def require(condition, message):
    if not condition:
        raise AssertionError(message)


async def smoke(build_result: Path):
    build = json.loads(build_result.read_text(encoding="utf-8"))
    executable = build_result.parent / "onedir" / "rmg" / ("rmg.exe" if os.name == "nt" else "rmg")
    require(executable.is_file(), f"Bundled executable is missing: {executable}")
    observed = []
    result = {"state": "failed", "version": build["version"], "platform": build["platform"],
              "executable": str(executable), "checks": observed,
              "real_targets": False, "default_home_changed": False, "global_install_changed": False}
    started_at = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="rmg testing smoke 中文 ' ") as temporary:
        base = Path(temporary).resolve()
        simulator_root = base / "simulator"
        home = simulator_root / "home"
        env = subprocess_environment(independent=True)
        env["PATH"] = str(Path(os.environ["SystemRoot"]) / "System32") if os.name == "nt" else "/usr/bin:/bin"
        env["RMG_HOME"] = str(home)
        env["CLAUDE_CONFIG_DIR"] = str(base / "isolated-claude")
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        simulator = None
        stderr_path = base / "simulator.stderr.log"
        cleanup_errors = []

        async def invoke(*arguments, expect=(0,), error_code=None, timeout=90):
            process = await asyncio.create_subprocess_exec(
                str(executable), "--json", "--home", str(home), *map(str, arguments),
                cwd=base, env=env, stdin=subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                creationflags=flags)
            try:
                stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
            except BaseException:
                if process.returncode is None:
                    process.kill()
                await process.communicate()
                raise
            require(process.returncode in expect,
                    f"Frozen CLI {arguments[:2]} exited {process.returncode}; "
                    f"stdout={stdout.decode('utf-8', errors='replace')[-8000:]}; "
                    f"stderr={stderr.decode('utf-8', errors='replace')[-4000:]}")
            payload = json.loads(stdout.decode("utf-8"))
            if error_code:
                require(payload.get("error", {}).get("code") == error_code,
                        f"Expected {error_code} from the frozen CLI: {payload}")
                return payload
            require(isinstance(payload, dict) and "error" not in payload,
                    f"Frozen CLI did not return a successful JSON object: {payload}")
            return payload

        async def stop_daemon():
            # Never call ensure(): cleanup must not start a source daemon.
            if not (home / "runtime" / "server.json").is_file():
                return
            client = Client(home, autostart=False)
            info = client.info()
            require(info is not None, "Private daemon descriptor could not be read during cleanup")
            if await client.healthy(info):
                await client.request(info, "server.stop", timeout=10)
            require(await wait_process_exit(info["pid"], timeout=15),
                    "Private test daemon did not exit after shutdown")

        with stderr_path.open("wb") as simulator_stderr:
            try:
                simulator = await asyncio.create_subprocess_exec(
                    str(executable), "--json", "--home", str(home),
                    "test", "simulator", "--directory", str(simulator_root),
                    cwd=base, env=env, stdin=subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE, stderr=simulator_stderr,
                    creationflags=flags)
                line = await asyncio.wait_for(simulator.stdout.readline(), timeout=45)
                require(line, "Bundled simulator exited without its ready record")
                ready = json.loads(line.decode("utf-8"))
                require(ready.get("ready") is True and ready.get("simulator") is True,
                        f"Unexpected simulator readiness response: {ready}")
                require(Path(ready["home"]).resolve() == home,
                        "Bundled simulator did not use its dedicated temporary home")
                for protocol in ("ssh", "telnet"):
                    host, port = ready[protocol].rsplit(":", 1)
                    require(host == "127.0.0.1" and 0 < int(port) < 65536,
                            f"Simulator {protocol} is not a loopback endpoint")
                observed.append({"check": "bundled_simulator", "ssh": ready["ssh"], "telnet": ready["telnet"]})

                runtime = await invoke("runtime-info")
                require(runtime.get("frozen") is True and runtime["version"] == build["version"],
                        "The tested CLI is not the requested frozen release")
                observed.append({"check": "frozen_runtime", "version": runtime["version"]})
                if foreground_mode():
                    await start_manager(executable, home, base, env)
                catalog = await invoke("test", "catalog")
                require({"sim-ssh", "sim-telnet"} <= {item["target"] for item in catalog["devices"]},
                        "The bundled simulator catalog lacks its SSH/Telnet devices")
                require("sim-prbs" in {item["name"] for item in catalog["tests"]},
                        "The bundled simulator catalog lacks sim-prbs")
                observed.append({"check": "catalog", "devices": len(catalog["devices"]), "tests": len(catalog["tests"])})

                run_ids = []
                for target, verdict in (("sim-ssh", "pass"), ("sim-telnet", "fail")):
                    parameters = base / f"{target}-parameters.json"
                    parameters.write_text(json.dumps({"duration": 0.2, "outcome": verdict}), encoding="utf-8")
                    preview = await invoke("test", "preflight", "sim-prbs", "--target", target,
                                           "--params-file", parameters)
                    require(preview.get("allowed") is True, f"Preflight blocked {target}: {preview}")
                    request_id = "frozen-smoke-" + target
                    receipt_args = ("test", "request-get", "--target", target, "--request-id", request_id)
                    await invoke(*receipt_args, expect=(1,), error_code="not_found")
                    arguments = ("test", "run", "sim-prbs", "--target", target,
                                 "--params-file", parameters, "--request-id", request_id,
                                 "--expected-revision", preview["revision"])
                    accepted = await invoke(*arguments, expect=(0, 1) if verdict == "fail" else (0,))
                    run_id = accepted["id"]
                    run_ids.append(run_id)
                    exit_code = 1 if verdict == "fail" else 0
                    status = await invoke("test", "status", run_id, "--wait", "--wait-timeout", "30",
                                          expect=(exit_code,))
                    require(status["state"] == "completed" and status["verdict"] == verdict,
                            f"Unexpected {target} verdict: {status}")
                    require(not status["resource_held"] and not status["log_incomplete"] and status["evidence"],
                            f"Completed {target} lacks complete evidence or retains ownership")
                    receipt = await invoke(*receipt_args, expect=(exit_code,))
                    require(receipt["id"] == run_id and receipt["verdict"] == verdict,
                            "Read-only receipt lookup did not return the original completed run")
                    duplicate = await invoke(*arguments, expect=(exit_code,))
                    require(duplicate["id"] == run_id and duplicate["state"] == "completed",
                            "A repeated stable request ID did not return the original completed run")

                    logs = await invoke("test", "logs", run_id)
                    require(f"RESULT {run_id} {verdict.upper()}" in logs["data"] and "中文 🧪" in logs["data"],
                            f"Normalized {target} output is missing result or split UTF-8 evidence")
                    require("\x1b" not in logs["data"] and not logs.get("gap") and not logs["log_incomplete"],
                            "Normalized evidence contains escape bytes or an unreported gap")
                    tail = await invoke("test", "logs", run_id, "--offset", logs["next_offset"])
                    require(tail["data"] == "", "Completed evidence cannot be read with a stable byte cursor")
                    events = await invoke("test", "logs", run_id, "--stream", "events")
                    event_rows = [json.loads(item) for item in events["data"].splitlines() if item]
                    require(sum(item.get("event") == "send_intent" for item in event_rows) == 1,
                            "Stable request deduplication produced more than one send intent")

                    report_path = base / f"{target}-report.json"
                    report = await invoke("test", "report", run_id, "--output", report_path, expect=(exit_code,))
                    saved = json.loads(report_path.read_text(encoding="utf-8"))
                    require(saved["id"] == run_id and saved["report"]["run"]["verdict"] == verdict,
                            "Exported JSON report disagrees with the test result")
                    require(report["report"]["evidence"] == status["evidence"], "Report evidence changed")
                    junit_path = base / f"{target}-junit.xml"
                    junit = await invoke("test", "report", run_id, "--format", "junit", "--output", junit_path,
                                         expect=(exit_code,))
                    xml = ET.fromstring(junit_path.read_text(encoding="utf-8"))
                    require(xml.tag == "testsuite" and xml.get("tests") == "1" and xml.get("errors") == "0"
                            and xml.get("failures") == str(exit_code), "JUnit verdict does not match the device result")
                    require(run_id in junit["content"], "JUnit does not identify its evidence run")
                    observed.append({"check": target, "id": run_id, "state": status["state"], "verdict": verdict,
                                     "deduplicated": True, "request_receipt_checked": True, "normalized_bytes": logs["next_offset"],
                                     "event_count": len(event_rows), "json_report": True, "junit_report": True})
                listed = await invoke("test", "list")
                require(len(listed["runs"]) == 2 and {item["id"] for item in listed["runs"]} == set(run_ids),
                        "Stable request deduplication created extra runs")
                require(simulator.returncode is None, "The simulator stopped unexpectedly during CLI smoke")
                result["state"] = "passed"
            except Exception as exc:
                result["error"] = {"type": type(exc).__name__, "message": str(exc)}
            finally:
                try:
                    await stop_daemon()
                except Exception as exc:
                    cleanup_errors.append(f"daemon: {type(exc).__name__}: {exc}")
                if simulator is not None:
                    try:
                        if simulator.returncode is None:
                            simulator.terminate()
                        try:
                            await asyncio.wait_for(simulator.communicate(), timeout=10)
                        except TimeoutError:
                            simulator.kill()
                            await simulator.communicate()
                    except Exception as exc:
                        cleanup_errors.append(f"simulator: {type(exc).__name__}: {exc}")
                result["cleanup"] = {"daemon_stopped": not any(item.startswith("daemon:") for item in cleanup_errors),
                                     "simulator_stopped": simulator is None or simulator.returncode is not None}
                if cleanup_errors:
                    result["state"] = "failed"
                    result["cleanup_errors"] = cleanup_errors
        if result["state"] != "passed":
            result["simulator_stderr"] = stderr_path.read_text(encoding="utf-8", errors="replace")[-8000:]
        result["elapsed_seconds"] = round(time.monotonic() - started_at, 2)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-result", type=Path, required=True)
    arguments = parser.parse_args()
    path = arguments.build_result.resolve()
    try:
        result = asyncio.run(smoke(path))
    except Exception as exc:
        result = {"state": "failed", "error": {"type": type(exc).__name__, "message": str(exc)}}
    output = path.with_name("testing-release-smoke-result.json")
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if callable(getattr(sys.stdout, "reconfigure", None)):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    raise SystemExit(0 if result["state"] == "passed" else 1)

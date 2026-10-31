"""Verify a shipped manager against an owned, real Linux/BusyBox Telnet shell.

The fixture enters a shell without username/password and echoes command input.
An independent authenticated SSH endpoint collects filesystem evidence only.
Windows uses --wsl-python; Linux can run the fixture locally. No real devices,
default installation, default home or default Skill are modified.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
from pathlib import Path
import shlex
import signal
import sys
import tempfile
import time
import uuid

import telnetlib3

from remote_mng.runtime import command_prefix
from smoke_device_usability_release import PrivateManager, require
from smoke_helper_release import FixtureHandle, LinuxShellFixture, api, write_json


class AutoTelnetFixture(LinuxShellFixture):
    def __init__(self, control, busybox=None):
        super().__init__(control, busybox)
        self.telnet_server = None
        self.telnet_writers, self.telnet_tasks = set(), set()
        self.telnet_connections = self.login_inputs = self.restricted_inputs = 0
        self.restricted_business_inputs = 0

    async def start(self):
        await super().start()
        self.telnet_server = await telnetlib3.create_server(
            "127.0.0.1", 0, shell=self.shell, encoding="utf-8", connect_maxwait=.1)
        self.metadata["telnet_port"] = self.telnet_server.sockets[0].getsockname()[1]
        write_json(self.control / "private-endpoint.json", self.metadata)

    async def shell(self, reader, writer):
        task = asyncio.current_task()
        self.telnet_tasks.add(task)
        self.telnet_writers.add(writer)
        self.telnet_connections += 1
        child = output = None
        try:
            mode_file = self.control / "MODE"
            mode = mode_file.read_text().strip() if mode_file.exists() else "shell"
            if mode in {"login", "restricted"}:
                writer.write("Password: " if mode == "login" else "BMC# ")
                await writer.drain()
                while line := await reader.readline():
                    if mode == "login":
                        self.login_inputs += 1
                    else:
                        self.restricted_inputs += 1
                        if "job-helper" in line or "rmg_runtime_init" in line or len(line) > 512:
                            self.restricted_business_inputs += 1
                    writer.write(line)
                    await writer.drain()
                return
            environment = {**os.environ, "HOME": str(getattr(self, "telnet_home", self.remote_home)), "LC_ALL": "C.UTF-8",
                           "RMG_HELPER_FIXTURE_OWNER": self.owner}
            if self.busybox:
                environment["PATH"] = str(self.bin)
            shell = [str(self.busybox), "sh"] if self.busybox else ["/bin/sh"]
            child = await asyncio.create_subprocess_exec(*shell, cwd=self.remote_home,
                env=environment, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT, start_new_session=True)

            async def forward():
                while data := await child.stdout.read(4096):
                    writer.write(data.decode(errors="replace").replace("\n", "\r\n"))
                    await writer.drain()

            output = asyncio.create_task(forward())
            writer.write("openUBMC-like direct-shell simulator\r\nroot@bmc:~# ")
            await writer.drain()
            while line := await reader.readline():
                writer.write(line)
                await writer.drain()
                child.stdin.write(line.replace("\r\n", "\n").encode())
                await child.stdin.drain()
        except (ConnectionError, BrokenPipeError):
            pass
        finally:
            if child is not None:
                child.stdin.close()
                with contextlib.suppress(TimeoutError, BrokenPipeError):
                    await asyncio.wait_for(child.wait(), 3)
                if child.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(child.pid, signal.SIGKILL)
                    await child.wait()
            if output is not None:
                output.cancel()
                await asyncio.gather(output, return_exceptions=True)
            writer.close()
            self.telnet_writers.discard(writer)
            self.telnet_tasks.discard(task)

    async def close(self):
        if self.telnet_server:
            self.telnet_server.close()
            await self.telnet_server.wait_closed()
        for writer in list(self.telnet_writers):
            writer.close()
        tasks = list(self.telnet_tasks)
        if tasks:
            try:
                await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 5)
            except TimeoutError:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        await super().close()
        path = self.control / "fixture-cleanup.json"
        report = json.loads(path.read_text())
        report.update(telnet_connections=self.telnet_connections, login_inputs=self.login_inputs,
                      restricted_inputs=self.restricted_inputs,
                      restricted_business_inputs=self.restricted_business_inputs)
        write_json(path, report)


class TelnetFixtureHandle(FixtureHandle):
    fixture_type = AutoTelnetFixture
    fixture_script = Path(__file__).resolve()

    async def start(self):
        await super().start()
        # The base handle keeps its authenticated SSH config for independent
        # evidence checks. The application receives only this Telnet endpoint.
        for _ in range(100):
            self.metadata = json.loads((self.control / "private-endpoint.json").read_text())
            if self.metadata.get("telnet_port"):
                break
            await asyncio.sleep(.05)
        require(bool(self.metadata.get("telnet_port")), "Telnet fixture did not become ready")
        self.target = {"protocol": "telnet", "host": "127.0.0.1",
                       "port": self.metadata["telnet_port"], "connect_timeout": 5}


async def fixture_only(options):
    control = options.workdir.resolve()
    require(control.is_dir() and (control / "OWNER").is_file(), "Missing fixture ownership marker")
    fixture = AutoTelnetFixture(control, options.busybox)
    try:
        await fixture.start()
        deadline = time.monotonic() + options.hold_seconds
        while not (control / "STOP-FIXTURE").exists() and time.monotonic() < deadline:
            await asyncio.sleep(.2)
    finally:
        await fixture.close()


async def scenario(options, base):
    started = time.monotonic()
    result = {"state": "failed", "checks": [], "real_targets": False,
              "helper": "actual Linux shell over direct-login loopback Telnet with echo",
              "manager_platform": sys.platform, "default_install_changed": False,
              "default_home_changed": False, "busybox_only_path": bool(options.busybox)}
    fixture = TelnetFixtureHandle(base, options)
    manager = PrivateManager(base, [str(options.binary.resolve())] if options.binary else command_prefix(), bool(options.binary))
    manager.environment.update(HOME=str(base / "user"), USERPROFILE=str(base / "user"),
        APPDATA=str(base / "user/appdata"), LOCALAPPDATA=str(base / "user/localappdata"),
        XDG_CONFIG_HOME=str(base / "user/config"), XDG_DATA_HOME=str(base / "user/data"),
        XDG_CACHE_HOME=str(base / "user/cache"))
    target, job, phase = "telnet-auto-lab", "auto-shell-job", "start"
    try:
        await fixture.start()
        await manager.start()
        runtime = await manager.run_binary("runtime-info")
        require(not options.binary or runtime["frozen"], "--binary must select a frozen runtime")
        require(not options.expected_version or runtime["version"] == options.expected_version, "Runtime version differs")
        result.update(version=runtime["version"], frozen=runtime["frozen"],
                      binary_sha256=hashlib.sha256(options.binary.read_bytes()).hexdigest() if options.binary else None)
        saved = await manager.admin("target.save", {"name": target, "mode": "create", "config": fixture.target,
            "remember_password": False, "dry_run": False, "expected_revision": (await manager.admin())["revision"]})
        require(saved["config"]["shell"] == "auto", "New direct-login Telnet does not default to automatic Shell detection")
        result["checks"].append("console_creates_default_auto_telnet_without_username_or_password")
        phase = "helper_install_and_storage"
        await manager.run_binary("helper", "health", target, error="helper_not_installed")
        installed = await api(manager, target, "helper/install")
        require(installed.get("verified"), "Console did not verify actual Telnet helper installation")
        health = await api(manager, target, "health")
        require(health.get("space_ready") and health.get("free_bytes", 0) > 0
                and isinstance(health.get("used_bytes"), int), "Storage health lacks actual measurements")
        require((await manager.run_binary("target", "inspect", target)).get("job_ready"), "Telnet diagnostics did not detect installed helper")
        result["checks"].append("cli_console_install_storage_and_diagnostics_use_verified_telnet_shell")
        phase = "actual_telnet_monitor_sample"
        # Limit this fixture to system metrics; do not inspect the WSL host's
        # default log paths or unrelated configuration files.
        await manager.rpc("monitor.configure", {"target": target, "settings": {"watch_paths": [], "log_paths": []}})
        monitored = (await manager.rpc("monitor.refresh", {"target": target}))["snapshot"]
        require(monitored.get("state") in {"online", "degraded"}
                and monitored.get("metrics", {}).get("boot_id")
                and isinstance(monitored.get("metrics", {}).get("uptime_seconds"), (int, float)),
                "Real Telnet monitor sample is unverified or lacks Linux metrics")
        result["monitor_sample"] = {"state": monitored["state"],
                                    "sessions_coverage": monitored.get("sessions", {}).get("coverage"),
                                    "linux_metrics_present": True}
        result["checks"].append("real_telnet_monitor_sample_parses_verified_linux_metrics")
        phase = "legacy_unknown_console_repair"
        legacy = "telnet-legacy-lab"
        await manager.admin("target.save", {"name": legacy, "mode": "create",
            "config": {**fixture.target, "shell": "unknown"}, "remember_password": False,
            "dry_run": False, "expected_revision": (await manager.admin())["revision"]})
        await api(manager, legacy, "health", error="helper_shell_required")
        before = await manager.admin()
        previous = next(item for item in before["targets"] if item["name"] == legacy)
        patch = {"name": legacy, "patch": {"shell": "auto"}, "expected_revision": before["revision"],
                 "expected_target_generation": previous["target_generation"]}
        preview = await manager.admin("target.patch", {**patch, "dry_run": True})
        require(preview["config"]["shell"] == "auto", "Legacy Shell mode preview differs")
        unchanged = next(item for item in (await manager.admin())["targets"] if item["name"] == legacy)
        require(unchanged["config"] == previous["config"], "Repair preview changed the device")
        applied = await manager.admin("target.patch", {**patch, "dry_run": False})
        after = await manager.admin()
        updated = next(item for item in after["targets"] if item["name"] == legacy)
        require(updated["config"] == {**previous["config"], "shell": "auto"}
                and updated["target_generation"] == previous["target_generation"]
                and after["revision"] == applied["revision"], "Repair changed fields beyond Shell mode")
        async with manager.http.post(manager.origin + f"/ui/api/targets/{legacy}/health",
                json={"expected_revision": after["revision"],
                      "expected_target_generation": updated["target_generation"]}) as response:
            checked = await response.json()
            require(response.status == 200 and checked.get("ok")
                    and checked["result"].get("space_ready") is True
                    and checked["result"].get("target_config_fingerprint") == updated["target_config_fingerprint"],
                    "Repaired legacy device did not pass bound console health")
        result["checks"].append("legacy_unknown_card_http_preview_apply_and_bound_health_preserve_device")
        phase = "durable_job"
        counter = fixture.metadata["remote_home"] + "/telnet-execution-count"
        command = "printf 'once\\n' >> " + shlex.quote(counter) + "; printf 'before\\n'; /bin/sleep 0.3; printf 'after\\n'"
        require((await manager.run_binary("job", "start", target, command, "--job-id", job))["job_id"] == job, "Job ID changed")
        for _ in range(50):
            status = await manager.run_binary("job", "status", target, job)
            logs = await manager.run_binary("job", "logs", target, job)
            if status.get("state") == "succeeded" and logs.get("eof"):
                break
            await asyncio.sleep(.1)
        else:
            raise AssertionError("Detached Telnet job did not finish")
        require(status.get("exit_code") == 0 and logs.get("data") == "before\nafter\n", "Persistent job evidence differs")
        require((await fixture.execute("wc -l < " + shlex.quote(counter))).strip() == "1", "Job was replayed")
        await manager.stop()
        await manager.start()
        require((await manager.run_binary("job", "logs", target, job))["data"] == logs["data"], "Job evidence lost after manager restart")
        result["checks"].append("detached_job_survives_telnet_connections_and_manager_restart_without_replay")
        phase = "changed_entry_is_not_trusted"
        (base / "MODE").write_text("login", encoding="ascii")
        await api(manager, target, "helper/install", error="login_required")
        (base / "MODE").write_text("restricted", encoding="ascii")
        await api(manager, target, "health", error="shell_not_confirmed")
        result["checks"].append("previous_shell_success_does_not_trust_new_login_or_echo_only_connection")
        result["state"] = "passed"
    except Exception as exc:
        result["error"] = {"phase": phase, "type": type(exc).__name__, "code": getattr(exc, "code", None),
                           "message": str(exc) if isinstance(exc, AssertionError) else "Inspect the isolated fixture log"}
    finally:
        errors = []
        try:
            await manager.stop()
        except Exception:
            errors.append("manager_shutdown")
        try:
            cleanup = await fixture.close()
            result["fixture_cleanup"] = cleanup
            if cleanup.get("login_inputs") or cleanup.get("restricted_business_inputs"):
                errors.append("unconfirmed_connection_received_business_input")
        except Exception:
            errors.append("fixture_shutdown")
        result["cleanup"] = {"manager_stopped": manager.daemon is None or manager.daemon.returncode is not None, "errors": errors}
        if errors:
            result["state"] = "failed"
        result["elapsed_seconds"] = round(time.monotonic() - started, 2)
    return result


async def smoke(options):
    if options.workdir:
        base = options.workdir.resolve()
        require(not base.exists(), "--workdir must be a new isolated directory")
        base.mkdir(parents=True)
        (base / "OWNER").write_text(uuid.uuid4().hex, encoding="ascii")
        return await scenario(options, base)
    with tempfile.TemporaryDirectory(prefix="rmg-telnet-auto-smoke-") as temporary:
        base = Path(temporary)
        (base / "OWNER").write_text(uuid.uuid4().hex, encoding="ascii")
        return await scenario(options, base)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--expected-version")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--workdir", type=Path)
    parser.add_argument("--hold-seconds", type=int, default=600)
    parser.add_argument("--fixture-only", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--wsl-distribution", default="Ubuntu")
    parser.add_argument("--wsl-python")
    parser.add_argument("--busybox")
    options = parser.parse_args()
    if options.fixture_only:
        asyncio.run(fixture_only(options))
    else:
        result = asyncio.run(smoke(options))
        if options.output:
            options.output.parent.mkdir(parents=True, exist_ok=True)
            write_json(options.output, result)
        print(json.dumps(result, ensure_ascii=True))
        raise SystemExit(0 if result["state"] == "passed" else 1)

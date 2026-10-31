"""Exercise the actual Linux helper through CLI and console HTTP APIs.

Linux runs an authenticated, loopback-only SSH server executing /bin/sh with a
temporary HOME. On Windows, --wsl-python starts the same owned fixture in WSL;
the Windows manager remains native. No real device, default installation or
default profile is used. --hold writes private-ui.json for manual/CUA checks
without printing its bearer URL. Touch STOP in --workdir to end a held fixture.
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
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid

import asyncssh

from remote_mng.runtime import command_prefix
from smoke_device_usability_release import PrivateManager, require


JOB = "helper-release-record"
HEALTHY = "helper-linux-lab"
CONFLICT = "helper-conflict-lab"


def write_json(path, data):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    temporary.replace(path)


class Authentication(asyncssh.SSHServer):
    def __init__(self, fixture):
        self.fixture = fixture

    def connection_made(self, connection):
        self.connection = connection
        self.fixture.connections.add(connection)

    def connection_lost(self, error):
        self.fixture.connections.discard(self.connection)

    def begin_auth(self, username):
        return True

    def public_key_auth_supported(self):
        return True

    def validate_public_key(self, username, key):
        return username == "smoke" and key == self.fixture.client_key.convert_to_public()


class LinuxShellFixture:
    def __init__(self, control, busybox=None):
        self.control = control
        self.busybox = Path(busybox).resolve() if busybox else None
        self.connections, self.tasks = set(), set()
        self.server = None
        self.remote_home = None
        self.owner = uuid.uuid4().hex
        self.commands = 0

    async def start(self):
        require(sys.platform.startswith("linux") and Path("/proc/sys/kernel/random/boot_id").is_file(),
                "Actual helper fixture requires Linux /proc and /bin/sh")
        self.remote_home = Path(tempfile.mkdtemp(prefix="rmg-helper-owned-"))
        if self.busybox:
            require(self.busybox.is_file(), "BusyBox fixture requires an existing executable")
            self.bin = self.remote_home / "bin"
            self.bin.mkdir()
            (self.bin / "busybox").symlink_to(self.busybox)
        self.conflict = self.remote_home / "conflicting helper" / "job-helper-v1.sh"
        self.conflict.mkdir(parents=True)
        (self.conflict / "preserve").write_text("unrelated evidence\n", encoding="utf-8")
        self.client_key = asyncssh.generate_private_key("ssh-ed25519")
        host_key = asyncssh.generate_private_key("ssh-ed25519")
        self.key_path = self.control / "fixture-client-key"
        self.key_path.write_bytes(self.client_key.export_private_key())
        self.key_path.chmod(0o600)
        self.server = await asyncssh.create_server(lambda: Authentication(self), "127.0.0.1", 0,
            server_host_keys=[host_key], process_factory=self.process,
            sftp_factory=lambda channel: asyncssh.SFTPServer(channel, chroot=str(self.remote_home)))
        self.metadata = {"port": self.server.get_port(), "host_key": host_key.export_public_key().decode().strip(),
                         "remote_home": str(self.remote_home), "fixture_pid": os.getpid(),
                         "implementation": "actual_busybox_unlinked_applets" if self.busybox else "actual_linux_bin_sh", "owner": self.owner}
        write_json(self.control / "private-endpoint.json", self.metadata)

    async def process(self, process):
        task = asyncio.current_task()
        self.tasks.add(task)
        child = None
        try:
            if not process.command:
                process.stderr.write("This release fixture supports SSH exec and SFTP only.\n")
                process.exit(126)
                return
            self.commands += 1
            environment = {**os.environ, "HOME": str(self.remote_home), "LC_ALL": "C.UTF-8",
                           "RMG_HELPER_FIXTURE_OWNER": self.owner}
            if self.busybox:
                environment["PATH"] = str(self.bin)
            shell = [str(self.busybox), "sh"] if self.busybox else ["/bin/sh"]
            child = await asyncio.create_subprocess_exec(*shell, "-c", process.command,
                cwd=self.remote_home, env=environment, stdin=subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True)
            stdout, stderr = await asyncio.wait_for(child.communicate(), 40)
            process.stdout.write(stdout.decode("utf-8", errors="replace"))
            process.stderr.write(stderr.decode("utf-8", errors="replace"))
            process.exit(child.returncode)
        except (ConnectionError, asyncssh.Error):
            pass
        finally:
            if child is not None and child.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(child.pid, signal.SIGKILL)
                await child.wait()
            self.tasks.discard(task)

    def owned_pids(self):
        marker = ("RMG_HELPER_FIXTURE_OWNER=" + self.owner).encode()
        result = []
        for entry in Path("/proc").iterdir():
            if entry.name.isdigit() and int(entry.name) != os.getpid():
                with contextlib.suppress(OSError):
                    if marker in (entry / "environ").read_bytes().split(b"\0"):
                        result.append(int(entry.name))
        return result

    async def close(self):
        if self.server:
            self.server.close()
            await self.server.wait_closed()
        connections = list(self.connections)
        for connection in connections:
            connection.close()
        await asyncio.gather(*(connection.wait_closed() for connection in connections), return_exceptions=True)
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        initial = self.owned_pids()
        for sig in (signal.SIGTERM, signal.SIGKILL):
            for pid in self.owned_pids():
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, sig)
            await asyncio.sleep(.15)
        remaining = self.owned_pids()
        # Only remove the exact mkdtemp root owned by this instance.
        if self.remote_home and not remaining:
            require(self.remote_home.parent == Path(tempfile.gettempdir())
                    and self.remote_home.name.startswith("rmg-helper-owned-"), "Unexpected fixture cleanup root")
            shutil.rmtree(self.remote_home)
        (self.control / "fixture-client-key").unlink(missing_ok=True)
        result = {"state": "passed" if not remaining else "failed", "owned_processes_reaped": len(initial),
                  "owned_processes_remaining": len(remaining),
                  "remote_home_removed": self.remote_home is None or not self.remote_home.exists(),
                  "commands_executed": self.commands}
        write_json(self.control / "fixture-cleanup.json", result)
        require(not remaining, "Owned Linux helper processes remained after fixture cleanup")


async def fixture_only(options):
    control = options.workdir.resolve()
    require(control.is_dir() and (control / "OWNER").is_file(), "Fixture control directory must have an ownership marker")
    fixture = LinuxShellFixture(control, options.busybox)
    try:
        await fixture.start()
        deadline = time.monotonic() + options.hold_seconds
        while not (control / "STOP-FIXTURE").exists() and time.monotonic() < deadline:
            await asyncio.sleep(.2)
    finally:
        await fixture.close()


class FixtureHandle:
    fixture_type = LinuxShellFixture
    fixture_script = Path(__file__).resolve()

    def __init__(self, control, options):
        self.control, self.options = control, options
        self.local, self.child, self.log = None, None, None

    async def start(self):
        if sys.platform.startswith("linux"):
            self.local = self.fixture_type(self.control, self.options.busybox)
            await self.local.start()
        else:
            require(os.name == "nt" and self.options.wsl_python,
                    "Windows needs --wsl-python pointing to a Linux Python with project dependencies")
            async def linux_path(path):
                child = await asyncio.create_subprocess_exec("wsl", "-d", self.options.wsl_distribution, "--exec",
                    "wslpath", "-a", path.as_posix(), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    creationflags=subprocess.CREATE_NO_WINDOW)
                stdout, _ = await child.communicate()
                require(child.returncode == 0, "Cannot map owned fixture paths into WSL")
                return stdout.decode().strip()
            script = await linux_path(self.fixture_script)
            control = await linux_path(self.control)
            source = await linux_path(Path(__file__).resolve().parents[1] / "src")
            self.log = (self.control / "fixture-private.log").open("wb")
            busybox_args = ["--busybox", self.options.busybox] if self.options.busybox else []
            self.child = await asyncio.create_subprocess_exec("wsl", "-d", self.options.wsl_distribution, "--exec",
                "env", "PYTHONPATH=" + source, self.options.wsl_python, script, "--fixture-only",
                "--workdir", control, "--hold-seconds", str(self.options.hold_seconds + 120), *busybox_args,
                stdout=self.log, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW)
            for _ in range(300):
                if (self.control / "private-endpoint.json").is_file():
                    break
                require(self.child.returncode is None, "WSL fixture exited; inspect its private log")
                await asyncio.sleep(.1)
            else:
                raise AssertionError("WSL fixture did not start")
        self.metadata = json.loads((self.control / "private-endpoint.json").read_text())
        known = self.control / "known_hosts"
        known.write_text(f"[127.0.0.1]:{self.metadata['port']} {self.metadata['host_key']}\n", encoding="utf-8")
        self.config = {"protocol": "ssh", "host": "127.0.0.1", "port": self.metadata["port"],
                       "username": "smoke", "known_hosts": str(known), "shell": "posix",
                       "client_keys": [str(self.control / "fixture-client-key")], "ssh_config": [], "connect_timeout": 5}

    async def execute(self, command):
        # These independent evidence checks are not the application's commands.
        # The fixture keeps its restricted PATH for every actual manager call.
        if self.options.busybox:
            command = "PATH=/usr/bin:/bin; export PATH; " + command
        async with asyncssh.connect("127.0.0.1", port=self.config["port"], username="smoke",
                known_hosts=self.config["known_hosts"], client_keys=self.config["client_keys"],
                config=[], agent_path=None) as connection:
            result = await connection.run(command, check=True, timeout=30)
            return result.stdout

    async def close(self):
        if self.local:
            await self.local.close()
        if self.child:
            (self.control / "STOP-FIXTURE").touch()
            await asyncio.wait_for(self.child.wait(), 30)
            require(self.child.returncode == 0, "Owned WSL fixture cleanup failed")
        if self.log:
            self.log.close()
        report = self.control / "fixture-cleanup.json"
        if report.exists():
            return json.loads(report.read_text())
        require(not self.child and not self.local, "Owned fixture did not confirm cleanup")
        return {"state": "not_started"}


async def api(manager, target, action, error=None):
    async with manager.http.post(manager.origin + f"/ui/api/targets/{target}/{action}", json={}) as response:
        payload = await response.json()
        code = payload.get("error", {}).get("code")
        if error:
            require(not payload.get("ok") and code == error, "Console API did not return " + error)
            return payload["error"]
        require(response.status == 200 and payload.get("ok"), "Console API failed: " + str(code))
        return payload["result"]


async def scenario(options, base):
    started = time.monotonic()
    result = {"state": "failed", "checks": [], "real_targets": False,
              "helper": "actual Linux shell over authenticated loopback SSH",
              "manager_platform": sys.platform, "default_install_changed": False, "default_home_changed": False}
    fixture = FixtureHandle(base, options)
    prefix = [str(options.binary.resolve())] if options.binary else command_prefix()
    manager = PrivateManager(base, prefix, bool(options.binary))
    manager.environment.update(HOME=str(base / "user"), USERPROFILE=str(base / "user"),
        APPDATA=str(base / "user/appdata"), LOCALAPPDATA=str(base / "user/localappdata"),
        XDG_CONFIG_HOME=str(base / "user/config"), XDG_DATA_HOME=str(base / "user/data"),
        XDG_CACHE_HOME=str(base / "user/cache"))
    phase = "start"
    try:
        await fixture.start()
        await manager.start()
        runtime = await manager.run_binary("runtime-info")
        require(not options.binary or runtime["frozen"], "--binary must select a frozen runtime")
        require(not options.expected_version or runtime["version"] == options.expected_version, "Unexpected runtime version")
        result.update(version=runtime["version"], frozen=runtime["frozen"],
                      binary_sha256=hashlib.sha256(options.binary.read_bytes()).hexdigest() if options.binary else None)
        for name, extra in ((HEALTHY, {}), (CONFLICT, {"helper_dir": fixture.metadata["remote_home"] + "/conflicting helper"})):
            await manager.admin("target.save", {"name": name, "mode": "create", "config": {**fixture.config, **extra},
                "remember_password": False, "dry_run": False, "expected_revision": (await manager.admin())["revision"]})
        if options.hold:
            write_json(base / "private-ui.json", {**await manager.rpc("server.ui"), "stop_file": str(base / "STOP"),
                       "targets": [HEALTHY, CONFLICT], "manager_pid": manager.daemon.pid})
            print(json.dumps({"state": "ready", "private_ui_file": str(base / "private-ui.json"),
                              "stop_file": str(base / "STOP"), "helper": result["helper"]}), flush=True)
            deadline = time.monotonic() + options.hold_seconds
            while not (base / "STOP").exists() and time.monotonic() < deadline:
                await asyncio.sleep(.2)
            result["checks"].append("held_fixture_stopped")
        else:
            phase = "missing_helper_error"
            await manager.run_binary("helper", "health", HEALTHY, error="helper_not_installed")
            await api(manager, HEALTHY, "health", error="helper_not_installed")
            result["checks"].append("cli_and_console_report_missing_helper")
            phase = "install_actual_helper"
            installed = await api(manager, HEALTHY, "helper/install")
            root = fixture.metadata["remote_home"] + "/.local/share/remote-mng"
            require(installed.get("installed") is True and installed.get("verified") is True,
                    "Console installation was not verified")
            require(installed["resolved_helper_dir"] == root and installed["helper_path"] == root + "/job-helper-v1.sh",
                    "Install did not return the actual path in the isolated HOME")
            output = await fixture.execute(f"test -f {shlex.quote(root + '/job-helper-v1.sh')} && "
                f"test -x {shlex.quote(root + '/job-helper-v1.sh')} && "
                f"find {shlex.quote(root + '/jobs')} -mindepth 1 -maxdepth 1 | wc -l")
            require(output.strip() == "0", "Installing helper unexpectedly submitted a job")
            result["checks"].append("console_install_publishes_verified_helper_without_jobs")
            phase = "fresh_inspect_and_storage"
            inspection = await manager.run_binary("target", "inspect", HEALTHY)
            require(inspection.get("job_ready"), "Fresh target inspection did not confirm the installed helper")
            health = await api(manager, HEALTHY, "health")
            require(health.get("protocol") == 1 and health.get("free_bytes", 0) > 0
                    and isinstance(health.get("used_bytes"), int) and health.get("space_ready") is True,
                    "Storage health lacks actual numeric results")
            require(health["helper_path"] == installed["helper_path"], "Health and installation resolved different paths")
            result["checks"].append("fresh_ssh_inspect_and_console_storage_show_actual_values")
            phase = "durable_job_before_upgrade"
            counter = fixture.metadata["remote_home"] + "/execution-count"
            command = "printf 'once\\n' >> " + shlex.quote(counter) + "; printf 'preserved helper output\\n'"
            submitted = await manager.run_binary("job", "start", HEALTHY, command, "--job-id", JOB)
            require(submitted.get("job_id") == JOB, "Helper job ID changed")
            for _ in range(100):
                status = await manager.run_binary("job", "status", HEALTHY, JOB)
                logs = await manager.run_binary("job", "logs", HEALTHY, JOB)
                if status.get("state") == "succeeded" and logs.get("eof"):
                    break
                await asyncio.sleep(.1)
            else:
                raise AssertionError("Real helper job did not finish and drain logs")
            require(status.get("exit_code") == 0 and logs.get("data") == "preserved helper output\n",
                    "Real helper did not persist successful job evidence")
            before = await fixture.execute(f"find {shlex.quote(root + '/jobs/' + JOB)} -type f -exec sha256sum {{}} \\; | sort")
            result["checks"].append("actual_detached_job_finishes_with_persisted_output")
            phase = "update_preserves_records"
            updated = await manager.run_binary("helper", "install", HEALTHY)
            require(updated.get("installed") and updated.get("verified"), "CLI update did not verify the helper")
            status_after = await manager.run_binary("job", "status", HEALTHY, JOB)
            logs_after = await manager.run_binary("job", "logs", HEALTHY, JOB)
            after = await fixture.execute(f"find {shlex.quote(root + '/jobs/' + JOB)} -type f -exec sha256sum {{}} \\; | sort")
            require(before == after and status_after["state"] == status["state"]
                    and status_after["exit_code"] == status["exit_code"] and logs_after["data"] == logs["data"],
                    "Helper update changed existing job evidence")
            require((await fixture.execute("wc -l < " + shlex.quote(counter))).strip() == "1",
                    "Updating helper submitted the existing job again")
            await manager.stop()
            await manager.start()
            require((await manager.run_binary("job", "logs", HEALTHY, JOB))["data"] == logs["data"],
                    "Job evidence was lost across a local manager restart")
            result["checks"].append("cli_update_and_manager_restart_preserve_job_files_without_reexecution")
            phase = "conflicting_helper_path"
            failure = await api(manager, CONFLICT, "helper/install", error="helper_path_conflict")
            require(failure.get("details", {}).get("helper_path", "").endswith("job-helper-v1.sh"),
                    "Conflict error did not identify the script path")
            await manager.run_binary("helper", "install", CONFLICT, error="helper_path_conflict")
            await api(manager, CONFLICT, "health", error="helper_not_installed")
            conflict = fixture.metadata["remote_home"] + "/conflicting helper/job-helper-v1.sh"
            evidence = await fixture.execute("test -d " + shlex.quote(conflict) + "; cat " + shlex.quote(conflict + "/preserve"))
            require(evidence == "unrelated evidence\n", "Conflicting path evidence was changed")
            result["checks"].append("directory_conflict_is_actionable_and_preserves_unrelated_files")
        result["state"] = "passed"
    except Exception as exc:
        result["error"] = {"phase": phase, "type": type(exc).__name__,
                           "code": getattr(exc, "code", None),
                           "message": str(exc) if isinstance(exc, AssertionError) else "Inspect the isolated fixture log"}
    finally:
        cleanup_errors = []
        try:
            await manager.stop()
        except Exception:
            cleanup_errors.append("manager_shutdown")
        if fixture.local or fixture.child:
            try:
                result["fixture_cleanup"] = await fixture.close()
            except Exception:
                cleanup_errors.append("fixture_shutdown")
        result["cleanup"] = {"manager_stopped": manager.daemon is None or manager.daemon.returncode is not None,
                             "errors": cleanup_errors}
        if cleanup_errors:
            result["state"] = "failed"
        result["elapsed_seconds"] = round(time.monotonic() - started, 2)
        if (base / "private-ui.json").exists():
            (base / "private-ui.json").unlink()
    return result


async def smoke(options):
    if options.workdir:
        base = options.workdir.resolve()
        require(not base.exists(), "--workdir must be a new isolated directory")
        base.mkdir(parents=True)
        (base / "OWNER").write_text(uuid.uuid4().hex, encoding="ascii")
        return await scenario(options, base)
    require(not options.hold, "--hold requires an explicit new --workdir")
    with tempfile.TemporaryDirectory(prefix="rmg-helper-smoke-") as temporary:
        base = Path(temporary)
        (base / "OWNER").write_text(uuid.uuid4().hex, encoding="ascii")
        return await scenario(options, base)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--expected-version")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--workdir", type=Path)
    parser.add_argument("--hold", action="store_true")
    parser.add_argument("--hold-seconds", type=int, default=1200)
    parser.add_argument("--fixture-only", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--wsl-distribution", default="Ubuntu")
    parser.add_argument("--wsl-python", help="WSL Python with AsyncSSH and project dependencies")
    parser.add_argument("--busybox", help="Existing Linux BusyBox executable; runs with only busybox linked in PATH")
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

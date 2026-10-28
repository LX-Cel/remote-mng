"""Validate remembered device logins and deletion through a shipped manager.

Run with the development Python environment, optionally passing --binary to an
installed/frozen rmg. Every manager, credential, host key and endpoint belongs to
a temporary directory or a loopback simulator. Secrets travel only in HTTP
bodies; output never includes passwords, bearer tokens or console URLs.

The SSH simulator implements a small helper protocol fixture, not a real shell.
This checks the shipped manager's historical job binding; shell-helper execution
and persistence remain covered by the separate helper/release tests.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
from urllib.parse import parse_qs, urlsplit
import uuid

import aiohttp
import asyncssh
import telnetlib3

from remote_mng.client import Client
from remote_mng.errors import RemoteError
from remote_mng.runtime import command_prefix, subprocess_environment


COMMAND = "printf 'rmg-smoke-command\\n'"
JOB_ID = "synthetic-history-job"


def require(condition, message):
    if not condition:
        raise AssertionError(message)


class SSHAuthentication(asyncssh.SSHServer):
    def __init__(self, endpoint):
        self.endpoint = endpoint

    def connection_made(self, connection):
        self.connection = connection
        self.endpoint.connections.add(connection)

    def connection_lost(self, error):
        self.endpoint.connections.discard(self.connection)

    def begin_auth(self, username):
        return True

    def password_auth_supported(self):
        return True

    def validate_password(self, username, password):
        allowed = username == "smoke" and password == self.endpoint.password
        if allowed:
            self.endpoint.authenticated += 1
        return allowed


class SSHFixture:
    def __init__(self, password, label):
        self.password, self.label = password, label
        self.connections = set()
        self.authenticated = 0
        self.commands = []
        self.jobs = set()

    async def start(self, known_hosts):
        key = asyncssh.generate_private_key("ssh-ed25519")
        self.server = await asyncssh.create_server(lambda: SSHAuthentication(self), "127.0.0.1", 0,
            server_host_keys=[key], process_factory=self.process)
        self.port = self.server.get_port()
        known_hosts.write_text(f"[127.0.0.1]:{self.port} {key.export_public_key().decode()}", encoding="utf-8")
        self.config = {"protocol": "ssh", "host": "127.0.0.1", "port": self.port,
                       "username": "smoke", "known_hosts": str(known_hosts),
                       "client_keys": [], "ssh_config": [], "connect_timeout": 5}

    async def process(self, process):
        command = process.command or ""
        self.commands.append(command)
        if command == COMMAND:
            output = "command-ok-" + self.label + "\n"
        else:
            match = re.search(r'sh "\$root/job-helper-v1\.sh" "\$root" (probe|start|status)(.*)', command)
            if not match:
                process.stderr.write("Unsupported simulator command\n")
                process.exit(127)
                return
            action, tail = match.groups()
            arguments = shlex.split(tail.strip().removesuffix(")").strip())
            if action == "probe":
                output = "protocol\t1\nsupported\ttrue\nstorage_protocol\t1\nlog_rotation\ttrue\n"
            elif arguments and arguments[0] == JOB_ID and action in {"start", "status"}:
                if action == "start":
                    self.jobs.add(JOB_ID)
                if JOB_ID not in self.jobs:
                    process.stderr.write("Unknown simulator job\n")
                    process.exit(1)
                    return
                output = f"job_id\t{JOB_ID}\nstate\tsucceeded\nexit_code\t0\nfinished_at\t1\n"
            else:
                process.exit(1)
                return
        process.stdout.write(output)
        process.exit(0)

    async def close(self):
        self.server.close()
        await self.server.wait_closed()
        for connection in list(self.connections):
            connection.close()
        await asyncio.gather(*(connection.wait_closed() for connection in list(self.connections)), return_exceptions=True)


class TelnetFixture:
    def __init__(self, password):
        self.password = password
        self.tasks = set()
        self.authenticated = 0

    async def start(self):
        self.server = await telnetlib3.create_server("127.0.0.1", 0, shell=self.shell,
                                                     encoding="utf-8", connect_maxwait=.2)
        self.config = {"protocol": "telnet", "host": "127.0.0.1",
            "port": self.server.sockets[0].getsockname()[1], "shell": "posix", "connect_timeout": 5,
            "login_steps": [{"expect": "login: ", "send": "smoke", "timeout": 3},
                            {"expect": "Password: ", "send_ref": "__device_password__", "timeout": 3},
                            {"expect": "ready> ", "timeout": 3}]}

    async def shell(self, reader, writer):
        task = asyncio.current_task()
        self.tasks.add(task)
        try:
            writer.write("login: ")
            await writer.drain()
            username = (await reader.readline()).strip()
            writer.write("Password: ")
            await writer.drain()
            password = (await reader.readline()).strip()
            if username != "smoke" or password != self.password:
                writer.write("Login failed\r\n")
                await writer.drain()
                return
            self.authenticated += 1
            writer.write("ready> ")
            await writer.drain()
            # Recognize only the manager's framed command. Never execute shell
            # input received over the simulator's listening socket.
            line = await reader.readline()
            tokens = shlex.split(line)
            if (len(tokens) >= 6 and re.fullmatch(r"[0-9a-f]{32};", tokens[2])
                    and tokens[3:5] == ["sh", "-c"] and tokens[5].rstrip(";") == COMMAND):
                token = tokens[2][:-1]
                writer.write(f"\r\n__RM_BEGIN_{token}__\r\ncommand-ok-telnet\r\n__RM_END_{token}__:0\r\n")
                await writer.drain()
                await reader.read()
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            writer.close()
            self.tasks.discard(task)

    async def close(self):
        self.server.close()
        await self.server.wait_closed()
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


class PrivateManager:
    def __init__(self, base, prefix, binary):
        self.base, self.home, self.prefix = base, base / "home", prefix
        self.home.mkdir()
        self.client = Client(self.home, autostart=False)
        self.environment = subprocess_environment(independent=True)
        self.environment.update(RMG_HOME=str(self.home), CLAUDE_CONFIG_DIR=str(base / "claude"))
        if not binary:
            self.environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
        self.flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self.daemon = None
        self.http = None
        self.info = None
        self.secrets = []

    def check_safe(self, value):
        data = value if isinstance(value, bytes) else json.dumps(value).encode("utf-8")
        require(not any(secret.encode() in data for secret in self.secrets), "A response or persisted file contains a synthetic secret")

    async def run_binary(self, *arguments, error=None):
        process = await asyncio.create_subprocess_exec(*self.prefix, "--json", "--home", str(self.home),
            *arguments, cwd=self.base, env=self.environment, stdin=subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, creationflags=self.flags)
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), 45)
        except BaseException:
            if process.returncode is None:
                process.kill()
            await process.communicate()
            raise
        self.check_safe(stdout)
        self.check_safe(stderr)
        payload = json.loads(stdout.decode("utf-8"))
        code = payload.get("error", {}).get("code") if isinstance(payload, dict) else None
        if error:
            require(process.returncode != 0 and code == error, "CLI did not reject with expected code " + error)
        else:
            require(process.returncode == 0 and not code, "CLI failed: " + str(code or process.returncode))
        return payload

    async def start(self):
        self.daemon = await asyncio.create_subprocess_exec(*self.prefix, "--home", str(self.home), "server", "run",
            cwd=self.base, env=self.environment, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=self.flags)
        for _ in range(300):
            self.info = self.client.info()
            if self.info and await self.client.healthy(self.info):
                break
            require(self.daemon.returncode is None, "Private manager exited during startup")
            await asyncio.sleep(.1)
        else:
            raise AssertionError("Private manager did not become ready")
        url = urlsplit((await self.rpc("server.ui"))["url"])
        require(url.hostname == "127.0.0.1", "Private console must be loopback")
        self.origin = f"{url.scheme}://{url.netloc}"
        token = parse_qs(url.fragment)["token"][0]
        self.http = aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=45),
            headers={"Origin": self.origin, "Authorization": "Bearer " + token})

    async def rpc(self, method, params=None):
        return await self.client.request(self.info, method, params)

    async def admin(self, action=None, params=None):
        async with self.http.request("POST" if action else "GET", self.origin + "/ui/api/admin" +
                                     ("/" + action if action else ""),
                                     **({"json": params or {}} if action else {})) as response:
            payload = await response.json()
            self.check_safe(payload)
            require(response.status == 200 and payload.get("ok"),
                    "Console API failed: " + str(payload.get("error", {}).get("code")))
            return payload["result"]

    async def stop(self):
        if self.http is not None:
            await self.http.close()
            self.http = None
        if self.daemon is None or self.daemon.returncode is not None:
            return
        try:
            if self.info and await self.client.healthy(self.info):
                await self.rpc("server.stop")
            await asyncio.wait_for(self.daemon.wait(), 15)
        except BaseException:
            if self.daemon.returncode is None:
                self.daemon.kill()
                await self.daemon.wait()
            raise


async def scenario(base, prefix, binary, mode, expected_version):
    result = {"mode": mode, "state": "failed", "checks": []}
    manager = PrivateManager(base, prefix, binary)
    secret = "SYNTHETIC-PASSWORD-" + uuid.uuid4().hex
    passphrase = "SYNTHETIC-MASTER-" + uuid.uuid4().hex
    manager.secrets = [secret, passphrase]
    original, replacement, telnet = SSHFixture(secret, "original"), SSHFixture(secret, "replacement"), TelnetFixture(secret)
    fixtures = []
    phase = "start_isolated_fixtures"
    try:
        for fixture, path in ((original, base / "old_known_hosts"), (replacement, base / "new_known_hosts")):
            await fixture.start(path)
            fixtures.append(fixture)
        await telnet.start()
        fixtures.append(telnet)
        await manager.start()
        phase = "runtime_provenance"
        runtime = await manager.run_binary("runtime-info")
        require(not binary or runtime["frozen"], "--binary must select a frozen runtime")
        require(not expected_version or runtime["version"] == expected_version, "Runtime version differs from --expected-version")
        result.update(version=runtime["version"], frozen=runtime["frozen"])
        state = await manager.admin()
        # Avoid writing a synthetic test key into a real Linux Secret Service.
        # Its noninteractive protocol is unit-tested separately. DPAPI is
        # self-contained: protected bytes stay in this temporary vault only.
        use_master = mode == "master" or state["vault"]["backend"] not in {"dpapi", "wsl_dpapi"}
        if use_master:
            await manager.admin("vault.setup", {"passphrase": passphrase})
        phase = "save_passwords_with_no_preview_writes"
        for name, config in (("ssh-lab", original.config), ("telnet-lab", telnet.config)):
            params = {"name": name, "mode": "create", "config": config, "password": secret,
                      "remember_password": True, "expected_revision": (await manager.admin())["revision"]}
            before = (manager.home / "credentials/vault.json").read_bytes() if (manager.home / "credentials/vault.json").exists() else None
            preview = await manager.admin("target.save", {**params, "dry_run": True})
            after = (manager.home / "credentials/vault.json").read_bytes() if (manager.home / "credentials/vault.json").exists() else None
            require(before == after and preview["dry_run"], "Preview wrote credential storage")
            saved = await manager.admin("target.save", {**params, "dry_run": False})
            require(saved["config"]["password_ref"].startswith("vault:"), "Device password was not remembered")
        result["checks"].append("console_password_save_and_preview_without_write")
        result["backend"] = (await manager.admin())["vault"]["backend"]

        async def execute_both():
            records = []
            for target, output in (("ssh-lab", "command-ok-original"), ("telnet-lab", "command-ok-telnet")):
                record = await manager.run_binary("exec", target, COMMAND, "--wait", "--wait-timeout", "15", "--timeout", "10")
                require(record["state"] == "succeeded", "Authenticated command did not finish")
                logs = await manager.run_binary("operation", "logs", record["id"])
                require(output in logs["data"], "Authenticated command output is missing")
                records.append(record)
            return records

        phase = "authenticated_ssh_and_telnet_before_restart"
        await execute_both()
        before_auth = (original.authenticated, telnet.authenticated)
        result["checks"].append("ssh_and_telnet_real_password_authentication_and_cli_commands")
        phase = "daemon_restart_and_unlock"
        await manager.stop()
        for path in manager.home.rglob("*"):
            if path.is_file():
                manager.check_safe(path.read_bytes())
        await manager.start()
        state = await manager.admin()
        if use_master:
            require(state["vault"]["state"] == "locked", "Master vault did not lock on restart")
            for target in ("ssh-lab", "telnet-lab"):
                await manager.run_binary("exec", target, COMMAND, "--wait", error="credential_locked")
            require((original.authenticated, telnet.authenticated) == before_auth, "Locked vault attempted authentication")
            await manager.admin("vault.unlock", {"passphrase": passphrase})
            result["checks"].append("one_master_unlock_restores_both_devices")
        else:
            require(state["vault"]["state"] == "ready", "OS protection did not unlock automatically")
            result["checks"].append("os_protection_automatically_recovers_after_restart")
        state = await manager.admin()
        require(all(target["authentication"]["state"] == "ready" for target in state["targets"]), "Device authentication did not recover")
        phase = "authenticated_ssh_and_telnet_after_restart"
        records = await execute_both()
        require(original.authenticated > before_auth[0] and telnet.authenticated > before_auth[1], "Both protocols must authenticate again after restart")
        result["checks"].append("both_protocols_authenticate_after_restart_without_password_reentry")

        phase = "completed_job_and_delete_review"
        job = await manager.run_binary("job", "start", "ssh-lab", "printf 'synthetic job\\n'", "--job-id", JOB_ID)
        require(job["state"] == "succeeded", "Helper protocol fixture did not create terminal history")
        status = await manager.run_binary("job", "status", "ssh-lab", JOB_ID)
        require(status["state"] == "succeeded", "Original helper job status is unavailable")
        for target in ("ssh-lab", "telnet-lab"):
            revision = (await manager.admin())["revision"]
            plan = await manager.admin("target.delete", {"name": target, "expected_revision": revision, "dry_run": True})
            require(plan["can_delete"] and not plan["blockers"], "Finished operations blocked device deletion")
            require(plan["history_counts"]["operations"] >= 2, "Delete review omitted completed command history")
            await manager.admin("target.delete", {"name": target, "expected_revision": revision,
                                                   "dry_run": False, "plan_id": plan["plan_id"]})
        require(not (await manager.admin())["targets"], "Deleted devices remain configured")
        for record in records:
            logs = await manager.run_binary("operation", "logs", record["id"])
            require("command-ok-" in logs["data"], "Deleting device removed historical command logs")
        result["checks"].append("finished_history_allows_delete_and_local_logs_are_retained")

        phase = "recreate_alias_without_rebinding_old_job"
        await manager.admin("target.save", {"name": "ssh-lab", "mode": "create", "config": replacement.config,
            "password": secret, "remember_password": True, "expected_revision": (await manager.admin())["revision"], "dry_run": False})
        record = await manager.run_binary("exec", "ssh-lab", COMMAND, "--wait", "--wait-timeout", "15")
        logs = await manager.run_binary("operation", "logs", record["id"])
        require("command-ok-replacement" in logs["data"], "Recreated device did not use the new endpoint")
        before_wire = (len(original.commands), len(replacement.commands), original.authenticated, replacement.authenticated)
        for action in ("status", "logs", "cancel"):
            await manager.run_binary("job", action, "ssh-lab", JOB_ID, error="target_binding_changed")
        require(before_wire == (len(original.commands), len(replacement.commands), original.authenticated, replacement.authenticated),
                "A historical helper operation reached a network endpoint")
        retained = await manager.run_binary("operation", "get", job["operation_id"])
        require(retained["state"] == "succeeded", "Historical helper evidence was deleted")
        result["checks"].append("same_alias_recreation_rejects_historical_job_status_logs_cancel_before_network")
        result["state"] = "passed"
    except Exception as exc:
        result["error"] = {"phase": phase, "type": type(exc).__name__,
                           "code": exc.code if isinstance(exc, RemoteError) else None,
                           "message": str(exc) if isinstance(exc, AssertionError) else "Smoke operation failed; no raw process output was exposed"}
    finally:
        cleanup = []
        try:
            await manager.stop()
        except Exception:
            cleanup.append("manager_shutdown")
        for fixture in reversed(fixtures):
            try:
                await fixture.close()
            except Exception:
                cleanup.append("loopback_fixture_shutdown")
        if cleanup:
            result["state"] = "failed"
            result["cleanup_errors"] = cleanup
        result["cleanup"] = {"manager_stopped": manager.daemon is None or manager.daemon.returncode is not None,
                             "loopback_fixtures_stopped": not cleanup}
    return result


async def smoke(options):
    started = time.monotonic()
    prefix = [str(options.binary.resolve())] if options.binary else command_prefix()
    if options.binary:
        require(options.binary.is_file(), "--binary must identify an existing frozen rmg executable")
    scenarios = []
    modes = ("auto", "master") if options.vault_mode == "both" else (options.vault_mode,)
    with tempfile.TemporaryDirectory(prefix="rmg device smoke 中文's ") as temporary:
        for mode in modes:
            base = Path(temporary).resolve() / mode
            base.mkdir()
            scenarios.append(await scenario(base, prefix, bool(options.binary), mode, options.expected_version))
    return {"state": "passed" if all(item["state"] == "passed" for item in scenarios) else "failed",
            "scenarios": scenarios, "elapsed_seconds": round(time.monotonic() - started, 2),
            "real_targets": False, "default_install_changed": False, "default_home_changed": False,
            "secret_service": "not exercised; Linux without Windows DPAPI uses a synthetic passphrase vault",
            "helper": "loopback protocol fixture; no remote shell helper installed"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, help="Actual installed/frozen rmg executable; omitted uses the source runtime")
    parser.add_argument("--expected-version", help="Require the tested runtime to report this version")
    parser.add_argument("--vault-mode", choices=("auto", "master", "both"), default="both")
    parser.add_argument("--output", type=Path, help="Optional JSON evidence path outside the temporary home")
    options = parser.parse_args()
    try:
        result = asyncio.run(smoke(options))
    except Exception as exc:
        result = {"state": "failed", "error": {"type": type(exc).__name__, "message": "Smoke startup or temporary cleanup failed"}}
    if options.output:
        options.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    with contextlib.suppress(AttributeError):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(result, ensure_ascii=True))
    raise SystemExit(0 if result["state"] == "passed" else 1)

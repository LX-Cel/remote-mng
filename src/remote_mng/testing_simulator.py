"""Loopback-only BMC/CTP protocol simulator, shipped for offline evaluation.

The invented TI dialect is deliberately labelled simulator-only. No remote
address, system sshd, shell execution, helper or user installation is involved.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
from pathlib import Path
import re
import time

import asyncssh
import telnetlib3

from .config import atomic_json
from .errors import RemoteError


class _LoopbackSSH(asyncssh.SSHServer):
    def begin_auth(self, username):
        return False  # Only an ephemeral 127.0.0.1 listener in a dedicated lab.


class CTPSimulator:
    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.servers = []
        self.jobs = {}
        self.tasks = set()
        self.clients = set()
        self.commands = []
        self.starts = []
        self.connections = 0

    async def start(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        key = asyncssh.generate_private_key("ssh-ed25519")

        async def ssh(process):
            if process.command:
                process.exit(126)
                return
            await self._client(process.stdin, process.stdout, telnet=False, disconnect=process.channel.close)

        async def telnet(reader, writer):
            await self._client(reader, writer, telnet=True, disconnect=writer.close)

        ssh_server = await asyncssh.create_server(_LoopbackSSH, "127.0.0.1", 0,
            server_host_keys=[key], process_factory=ssh, encoding=None, line_editor=False)
        self.servers.append(ssh_server)
        telnet_server = await telnetlib3.create_server("127.0.0.1", 0, shell=telnet, encoding=False,
            connect_maxwait=0.2)
        self.servers.append(telnet_server)
        self.ssh_port = ssh_server.get_port()
        self.telnet_port = telnet_server.sockets[0].getsockname()[1]
        known = self.directory / "known_hosts"
        known.write_text(f"[127.0.0.1]:{self.ssh_port} {key.export_public_key().decode()}", encoding="utf-8")
        self.known_hosts = str(known)
        return self

    def document(self):
        targets = {
            "sim-ssh": {"protocol": "ssh", "host": "127.0.0.1", "port": self.ssh_port,
                        "username": "demo", "known_hosts": self.known_hosts,
                        "client_keys": [], "ssh_config": [], "encoding": "utf-8", "shell": "unknown"},
            "sim-telnet": {"protocol": "telnet", "host": "127.0.0.1", "port": self.telnet_port,
                           "encoding": "utf-8", "shell": "unknown", "login_steps": [
                               {"expect": "login: $", "send": "demo"},
                               {"expect": "Password: $", "send": "simulator"},
                               {"expect": "BMC# $"}]},
        }
        definition = {
            "description": "模拟 CTP 测试：验证排队、结果与恢复，不适用于真实设备",
            "allowed_targets": list(targets), "enabled": True, "validation": "simulator", "risk": "low",
            "parameters": {
                "duration": {"type": "number", "minimum": 0.01, "maximum": 1800, "default": 1},
                "mode": {"type": "string", "enum": ["sync", "async"], "default": "async"},
                "outcome": {"type": "string", "enum": ["pass", "fail", "silent", "drop", "query"], "default": "pass"},
            },
            "command": "TI RUN {run_id} {duration} {mode} {outcome}", "mode": "async",
            "timeout_seconds": 1900, "poll_interval_seconds": 1, "start_pattern": "BEGIN {run_id}",
            "success_pattern": r"RESULT {run_id} PASS errors=(?P<errors>\d+) macro=(?P<macro>\d+) lane=(?P<lane>\d+)",
            "failure_pattern": r"RESULT {run_id} FAIL errors=(?P<errors>\d+) macro=(?P<macro>\d+) lane=(?P<lane>\d+)",
            "query_command": "STATUS {run_id}", "cancel_command": "CANCEL {run_id}",
            "cancel_pattern": "CANCELLED {run_id}",
        }
        return {"targets": targets,
                "profiles": {"sim-ctp": {"name": "模拟 CTP", "enter": "ctp", "prompt": "CTP> $",
                                            "exit": "exit", "exit_prompt": "BMC# $", "timeout": 5}},
                "testing": {"devices": {name: {"profile": "sim-ctp", "resources": ["sim-board"], "enabled": True}
                                           for name in targets},
                            "definitions": {"sim-prbs": definition}, "settings": {}}}

    async def _line(self, reader):
        buf = bytearray()
        while True:
            value = await reader.read(1)
            if not value:
                return None
            if isinstance(value, str):
                value = value.encode()
            if value in (b"\n", b"\r"):
                if buf:
                    return buf.decode("utf-8", errors="replace")
                continue
            buf.extend(value)
            if len(buf) > 4096:
                return None

    async def _client(self, reader, writer, *, telnet, disconnect):
        self.connections += 1
        self.clients.add(disconnect)

        async def emit(value):
            data = value.encode("utf-8") if isinstance(value, str) else value
            try:
                writer.write(data)
                await writer.drain()
            except (OSError, asyncssh.Error, ConnectionError):
                pass

        try:
            if telnet:
                await emit("login: ")
                if await self._line(reader) != "demo":
                    return
                await emit("Password: ")
                if await self._line(reader) != "simulator":
                    return
            await emit("BMC# ")
            frontend = False
            while (line := await self._line(reader)) is not None:
                self.commands.append(line)
                if line == "ctp" and not frontend:
                    frontend = True
                    await emit("\r\nCTP SIMULATOR — 非真实 TI 协议\r\nCTP> ")
                    continue
                if line == "exit":
                    frontend = False
                    await emit("\r\nBMC# ")
                    continue
                if not frontend:
                    await emit("\r\nUse ctp to enter the simulator.\r\nBMC# ")
                    continue
                match = re.fullmatch(r"TI RUN ([\w-]+) ([\d.]+) (sync|async) (pass|fail|silent|drop|query)", line)
                if match:
                    run_id, duration, mode, outcome = match.groups()
                    if run_id in self.jobs:
                        await emit("\r\nDUPLICATE " + run_id + "\r\n")
                        continue
                    duration = min(1800, max(0.01, float(duration)))
                    job = {"id": run_id, "state": "running", "outcome": outcome, "started_at": time.time()}
                    self.jobs[run_id] = job
                    self.starts.append(run_id)
                    await emit(f"\r\nBEGIN {run_id}\r\n")
                    # Old results, early prompts and split terminal controls must
                    # never be mistaken for this test's final outcome.
                    await emit("PASS\r\nRESULT old-run PASS errors=0 macro=0 lane=1\r\n\x1b[?20")
                    await asyncio.sleep(0)
                    await emit("04h\x1b]0;simulated title\x07")
                    if outcome == "drop":
                        disconnect()
                    task = asyncio.create_task(self._execute(job, duration, outcome, emit))
                    job["task"] = task
                    self.tasks.add(task)
                    task.add_done_callback(self.tasks.discard)
                    if mode == "sync":
                        await asyncio.shield(task)
                    await emit("CTP> ")
                elif line.startswith("STATUS "):
                    run_id = line.partition(" ")[2]
                    job = self.jobs.get(run_id)
                    if job:
                        await emit(f"\r\nBEGIN {run_id}\r\n")
                        await emit(self._result(job) if job["state"] != "running" else f"RUNNING {run_id}\r\n")
                    else:
                        await emit(f"\r\nNOT_FOUND {run_id}\r\n")
                    await emit("CTP> ")
                elif line.startswith("CANCEL "):
                    run_id = line.partition(" ")[2]
                    job = self.jobs.get(run_id)
                    if job and job["state"] == "running":
                        job["state"] = "cancelled"
                        job["task"].cancel()
                        await asyncio.gather(job["task"], return_exceptions=True)
                        await emit(f"\r\nCANCELLED {run_id}\r\nCTP> ")
                    else:
                        await emit("\r\nCANCEL_NOT_CONFIRMED\r\nCTP> ")
                else:
                    await emit("\r\nUNKNOWN_COMMAND\r\nCTP> ")
        except (OSError, asyncssh.Error, ConnectionError):
            pass
        finally:
            self.clients.discard(disconnect)
            disconnect()

    def _result(self, job):
        if job["state"] == "cancelled":
            return f"CANCELLED {job['id']}\r\n"
        verdict = "FAIL" if job["outcome"] == "fail" else "PASS"
        errors = 3 if verdict == "FAIL" else 0
        return f"RESULT {job['id']} {verdict} errors={errors} macro=0 lane=1\r\n"

    async def _execute(self, job, duration, outcome, emit):
        for n in range(3):
            await asyncio.sleep(duration / 3)
            if outcome not in {"silent", "query"}:
                await emit(f"\r\nPROGRESS {job['id']} {n + 1}/3\r\n")
        if outcome == "silent":
            return  # Deliberately ambiguous: no completion evidence.
        job["state"] = "completed"
        if outcome == "query":
            return  # Only the approved STATUS command can observe completion.
        for part in (b"\xe4\xb8", b"\xad\xe6\x96\x87 \xf0\x9f", b"\xa7\xaa\r\n"):
            await emit(part)
        await emit(self._result(job))

    async def close(self):
        for disconnect in list(self.clients):
            with contextlib.suppress(Exception):
                disconnect()
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        for server in self.servers:
            server.close()
            await server.wait_closed()


async def run(directory):
    root = Path(directory).resolve()
    if root.exists():
        raise RemoteError("simulator_directory_exists", "Choose a new directory for an isolated simulator; existing data is never overwritten")
    simulator = CTPSimulator(root)
    try:
        await simulator.start()
        home = root / "home"
        home.mkdir()
        atomic_json(home / "config.json", simulator.document())
        print(json.dumps({"ready": True, "simulator": True, "home": str(home),
                          "ssh": f"127.0.0.1:{simulator.ssh_port}", "telnet": f"127.0.0.1:{simulator.telnet_port}",
                          "advice": "Keep this simulator running. Use rmg --home <home> test catalog or ui. No real device is involved."},
                         ensure_ascii=False), flush=True)
        await asyncio.Event().wait()
    finally:
        await simulator.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", required=True)
    args = parser.parse_args()
    try:
        asyncio.run(run(args.directory))
    except KeyboardInterrupt:
        pass

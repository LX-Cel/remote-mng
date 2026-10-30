"""Loopback-only observation simulator. Never executes received shell commands."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
from pathlib import Path
import re
import time

import asyncssh
import telnetlib3

from .config import atomic_json
from .errors import RemoteError


class _SSH(asyncssh.SSHServer):
    def __init__(self, simulator):
        self.simulator = simulator

    def connection_made(self, connection):
        self.connection = connection
        self.simulator.connections.add(connection)

    def connection_lost(self, exc):
        self.simulator.connections.discard(self.connection)

    def begin_auth(self, username):
        return False


class MonitorSimulator:
    """Invented openUBMC-like observations, distinct from real firmware validation."""
    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.servers, self.connections, self.clients, self.tasks = [], set(), set(), set()
        self.samples = 0
        self.revision = 0
        self.started = time.monotonic()
        self.auto_changes = False
        self.offline = False
        self.session_data = "root pts/0 2026-10-31 10:00 (192.0.2.10)\nroot pts/1 2026-10-31 10:01 (192.0.2.11)"

    def response(self, command):
        nonce = re.search(r"RMG_MON_NONCE=([a-f0-9]{32})", command)
        if not nonce or len(command) > 65536:
            return None
        self.samples += 1
        revision = int((time.monotonic() - self.started) // 30) if self.auto_changes else self.revision
        payload = f"SIMULATOR revision={revision} configuration observed\n".encode()
        offset_match = re.search(r"rmg_log 0 [^\r\n]+ (\d+)", command)
        offset = int(offset_match[1]) if offset_match else 0
        # A new simulated inode on each revision makes rotation visible.
        identity = f"1:{revision + 1}"
        start = min(offset, len(payload)) if identity in command else 0
        raw = {"nonce": nonce[1], "boot_id": "simulated-boot", "uptime": "3600 0", "hostname": "openubmc-simulator",
               "load": "0.1 0.2 0.3", "memory": "MemTotal: 1048576 kB\nMemAvailable: 786432 kB\n",
               "cpu": f"cpu {100 + self.samples * 10} 0 10 {900 + self.samples * 90} 0 0 0 0\n",
               "disk": "/dev/sim 102400 51200 51200 50% /", "remote_time": str(int(time.time())),
               "collector_tty": "", "sessions_source": "who", "sessions": self.session_data,
               "file_0": f"{100 + revision} 20", "file_1": "200 20", "file_2": "unavailable",
               "log_status_0": "ok", "log_meta_0": f"{identity}|{start}|{len(payload)}|{int(start == 0)}",
               "log_data_0": base64.b64encode(payload[start:]).decode(), "done": nonce[1]}
        return "\n".join("RMG_MON_1\t" + key + "\t" + base64.b64encode(value.encode()).decode() for key, value in raw.items()) + "\n"

    async def _ssh(self, process):
        result = self.response(process.command or "")
        if result is None or self.offline:
            process.exit(125)
        else:
            process.stdout.write(result)
            process.exit(0)

    async def _telnet(self, reader, writer):
        task = asyncio.current_task()
        self.tasks.add(task)
        self.clients.add(writer)
        try:
            writer.write(b"SIMULATOR: passwordless Linux shell\r\nroot# ")
            await writer.drain()
            command = b""
            async with asyncio.timeout(20):
                while len(command) <= 65536:
                    chunk = await reader.read(4096)
                    if not chunk:
                        return
                    command += chunk
                    if command.endswith(b'"$?"\r\n') or command.endswith(b'"$?"\n'):
                        break
            text = command.decode("utf-8", errors="replace")
            result = self.response(text)
            token = re.search(r" ([a-f0-9]{32});", text)
            if result is not None and token and not self.offline:
                writer.write((f"\r\n__RM_BEGIN_{token[1]}__\r\n" + result + f"\r\n__RM_END_{token[1]}__:0\r\nroot# ").encode())
                await writer.drain()
                await reader.read(1)
        except (OSError, TimeoutError):
            pass
        finally:
            writer.close()
            self.clients.discard(writer)
            self.tasks.discard(task)

    async def start(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        key = asyncssh.generate_private_key("ssh-ed25519")
        ssh = await asyncssh.create_server(lambda: _SSH(self), "127.0.0.1", 0, server_host_keys=[key], process_factory=self._ssh)
        self.servers.append(ssh)
        telnet = await telnetlib3.create_server("127.0.0.1", 0, shell=self._telnet, encoding=False, connect_maxwait=.1)
        self.servers.append(telnet)
        self.ssh_port, self.telnet_port = ssh.get_port(), telnet.sockets[0].getsockname()[1]
        known = self.directory / "known_hosts"
        known.write_text(f"[127.0.0.1]:{self.ssh_port} {key.export_public_key().decode()}", encoding="utf-8")
        self.targets = {
            "observe-ssh": {"protocol": "ssh", "host": "127.0.0.1", "port": self.ssh_port, "username": "demo", "shell": "posix",
                            "known_hosts": str(known), "client_keys": [], "ssh_config": []},
            "observe-telnet": {"protocol": "telnet", "host": "127.0.0.1", "port": self.telnet_port,
                               "shell": "posix", "login_steps": [{"expect": "root# $"}]} }
        return self

    async def close(self):
        for server in self.servers:
            server.close()
            await server.wait_closed()
        for connection in list(self.connections):
            connection.close()
        for writer in list(self.clients):
            writer.close()
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.gather(*(c.wait_closed() for c in list(self.connections)), return_exceptions=True)


async def run(directory):
    root = Path(directory).resolve()
    if root.exists():
        raise RemoteError("simulator_directory_exists", "请选择新的模拟器目录，不会覆盖已有配置。")
    simulator = MonitorSimulator(root)
    try:
        await simulator.start()
        simulator.auto_changes = True
        home = root / "home"
        home.mkdir()
        atomic_json(home / "config.json", {"targets": simulator.targets})
        print(json.dumps({"ready": True, "simulator": True, "home": str(home),
                          "advice": "Use rmg --home <home> ui or monitor refresh observe-ssh. Changes are simulated every 30 seconds; keep this process running."}), flush=True)
        await asyncio.Event().wait()
    finally:
        with contextlib.suppress(Exception):
            await simulator.close()

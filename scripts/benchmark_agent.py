"""Opt in with python scripts/run_tests.py -q -s scripts/benchmark_agent.py.

OpenSSH (including SFTP-based scp), a real rmg manager, CLI processes and one
compact MCP stdio server talk to a disposable loopback fixture. No remote OS
commands run. First calls include new SSH sessions, separate from manager/MCP
startup. Warm medians exclude those first calls. Receipt sizes are stdout or
MCP tool text in bytes, excluding protocol framing and stderr.
"""
import asyncio
from collections import Counter
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import re
import shutil
from statistics import median
import subprocess
import sys
from time import perf_counter

import asyncssh
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
import pytest

from remote_mng.client import Client
from remote_mng.config import Config
from remote_mng.session_shell import enable_command, frame_command


HOST = "127.0.0.1"
PWD = "/home/dev\n"
BLOCK = b"x" * 1048576
RMG = [sys.executable, "-B", "-P", "-m", "remote_mng"]
SHELLS = ("ssh", "run_auto", "run_explicit", "mcp_compact_explicit")


def elapsed(start):
    return round(1000 * (perf_counter() - start), 2)


def report(name, **values):
    print(json.dumps({"benchmark": name, **values}, sort_keys=True))


@asynccontextmanager
async def fixture(root, counts):
    class Login(asyncssh.SSHServer):
        def begin_auth(self, username):
            counts["logins"] += 1
            return username != "fixture"

    class Files(asyncssh.SFTPServer):
        def write(self, file_obj, offset, data):
            counts["uploads"] += int(offset == 0)
            counts["uploaded_bytes"] += len(data)
            return super().write(file_obj, offset, data)

        def exit(self):
            # OpenSSH scp expects an exit status from the SFTP subsystem.
            self._chan.exit(0)

    async def shell(process):
        if process.command is not None:
            if process.command != "pwd":
                process.exit(1)
                return
            counts["commands"] += 1
            process.stdout.write(PWD)
            process.exit(0)
            return
        process.stdout.write("fixture@lab:~$ ")
        async for raw in process.stdin:
            line = raw.rstrip("\r\n")
            match = re.search(r"RMG:([a-f0-9]{32}):", line)
            if match and line == enable_command(match[1]):
                counts["probes"] += 1
                process.stdout.write(f"\x1eRMG:{match[1]}:READY:hi:0:1\x1f")
            elif match and line == frame_command("pwd", match[1]):
                counts["commands"] += 1
                process.stdout.write(f"\x1eRMG:{match[1]}:BEGIN\x1f{PWD}"
                                     f"\x1eRMG:{match[1]}:END:0:hi:0:1\x1ffixture@lab:~$ ")
            else:
                process.exit(1)
                return

    key = asyncssh.generate_private_key("ssh-ed25519")
    async with await asyncssh.create_server(
        Login, HOST, 0, server_host_keys=[key], line_editor=False, process_factory=shell,
        sftp_factory=lambda channel: Files(channel, chroot=str(root)),
    ) as server:
        port = server.get_port()
        known = root.parent / "known_hosts"
        known.write_text(f"[{HOST}]:{port} " + key.export_public_key().decode(), encoding="utf-8")
        yield port, known


@asynccontextmanager
async def manager(home, options):
    start = perf_counter()
    client = Client(home, autostart=False)
    proc = subprocess.Popen([*RMG, "server", "run"], stdout=subprocess.DEVNULL, **options)
    try:
        async with asyncio.timeout(25):
            while not client.info():
                assert proc.poll() is None, "Isolated manager failed to start"
                await asyncio.sleep(0.01)
            await client.call("server.ping")
        report("manager", startup_ms=elapsed(start))
        yield
    finally:
        try:
            if proc.poll() is None and client.info():
                await client.call("server.stop")
                assert await asyncio.to_thread(proc.wait, 10) == 0
        finally:
            if proc.poll() is None:
                proc.kill()
                await asyncio.to_thread(proc.wait, 5)


@asynccontextmanager
async def compact_client(options):
    params = StdioServerParameters(command=sys.executable, args=[*RMG[1:], "mcp", "--compact"],
                                   cwd=str(options["cwd"]), env=options["env"])
    start = perf_counter()
    with open(os.devnull, "w") as errors:
        async with stdio_client(params, errlog=errors) as streams, ClientSession(*streams) as mcp:
            await mcp.initialize()
            startup = elapsed(start)
            start = perf_counter()
            tools = await mcp.list_tools()
            report("mcp_compact", startup_ms=startup, list_ms=elapsed(start), tools=len(tools.tools))
            yield mcp


async def sample(names, repetitions, invoke, counts):
    """Rotate invocation order. Split the first call and its traffic from subsequent calls."""
    samples = {name: [] for name in names}
    traffic = {name: Counter() for name in names}
    for i in range(repetitions + 1):
        offset = i % len(names)
        for name in names[offset:] + names[:offset]:
            before = counts.copy()
            ms, size = await invoke(name, i)
            fields = ("logins", "commands", "probes") if name in SHELLS else ("logins", "uploads", "uploaded_bytes")
            sent = {key: counts[key] - before[key] for key in fields}
            if name in SHELLS:
                assert sent["commands"] == 1
                assert sent["logins"] == int(name == "ssh" or i == 0)
                assert sent["probes"] == int(name != "ssh" and i == 0)
            else:
                assert sent["uploads"] == 1 and sent["uploaded_bytes"] == len(BLOCK)
                assert sent["logins"] == 1
            if i == 0:
                report(name, phase="first", ms=ms, receipt_bytes=size, traffic=sent)
            else:
                samples[name].append((ms, size))
                traffic[name].update(sent)
    for name, rows in samples.items():
        times, sizes = zip(*rows)
        report(name, phase="warm", samples=repetitions, median_ms=round(median(times), 2),
               median_receipt_bytes=median(sizes), traffic=traffic[name])


async def test_agent_loopback(tmp_path):
    ssh, scp = shutil.which("ssh"), shutil.which("scp")
    if not ssh or not scp:
        pytest.skip("Install OpenSSH with SFTP-based scp to run this benchmark")
    home, root = tmp_path / "state", tmp_path / "files"
    root.mkdir()
    source = tmp_path / "block.bin"
    source.write_bytes(BLOCK)
    env = {k: os.environ[k] for k in ("PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR") if k in os.environ}
    env.update(HOME=str(tmp_path), USERPROFILE=str(tmp_path), APPDATA=str(tmp_path), LOCALAPPDATA=str(tmp_path),
               PROGRAMDATA=str(tmp_path), USER="fixture", LOGNAME="fixture", USERNAME="fixture",
               TMP=str(tmp_path), TEMP=str(tmp_path), TMPDIR=str(tmp_path), RMG_CLIENT_ID="loopback-benchmark",
               RMG_HOME=str(home), RMG_INSTALL_ROOT=str(tmp_path / "install"), CLAUDE_CONFIG_DIR=str(tmp_path / "claude"),
               PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"), PYTHONNOUSERSITE="1", PYTHONUTF8="1")
    options = dict(env=env, cwd=tmp_path, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    async def execute(args):
        start = perf_counter()
        result = await asyncio.to_thread(subprocess.run, args, stdout=subprocess.PIPE, timeout=20, **options)
        ms = elapsed(start)
        if result.returncode:
            error = re.search(rb'"code":"([a-z_]+)"', result.stdout)
            detail = error[1].decode() if error else str(result.returncode)
            pytest.fail(f"Loopback {Path(args[0]).name} failed ({detail})")
        return ms, result.stdout

    counts = Counter()
    async with fixture(root, counts) as (port, known):
        # Independent aliases give each shared path its own cold shell.
        for alias in SHELLS[1:]:
            Config(home).put(alias, {"protocol": "ssh", "host": HOST, "port": port, "username": "fixture",
                                     "known_hosts": str(known), "client_keys": [], "ssh_config": [], "connect_timeout": 3})
        options_ssh = ["-F", "none", "-oBatchMode=yes", "-oConnectTimeout=3", "-oIdentityAgent=none",
                       "-oIdentityFile=none", "-oStrictHostKeyChecking=yes", "-oGlobalKnownHostsFile=none",
                       f'-oUserKnownHostsFile="{known.as_posix()}"']
        remote = "fixture@" + HOST

        async def upload(name, i):
            path = f"{name}-{i}.bin"
            if name == "scp":
                ms, out = await execute([scp, *options_ssh, "-P", str(port), source.name, remote + ":/" + path])
            elif name == "mcp_transfer":
                start = perf_counter()
                result = await mcp.call_tool("transfer", {"target": SHELLS[1], "local_path": str(source),
                                                           "remote_path": "/" + path})
                ms = elapsed(start)
                assert not result.is_error
                out = result.content[0].text.encode()
            else:
                ms, out = await execute([*RMG, "--json", "transfer", SHELLS[1], str(source), "/" + path])
            if name != "scp":
                receipt = json.loads(out)
                assert receipt["state"] == "succeeded" and receipt["verification"] == "sha256"
            assert (root / path).read_bytes() == BLOCK
            return ms, len(out)

        async def command(name, i):
            rid = f"{i:032d}"  # Same length as generated IDs.
            if name == "ssh":
                ms, out = await execute([ssh, *options_ssh, "-p", str(port), remote, "pwd"])
                assert out.strip() == PWD.strip().encode()
                return ms, len(out)
            if name == "mcp_compact_explicit":
                start = perf_counter()
                result = await mcp.call_tool("run", {"target": name, "command": "pwd", "request_id": rid})
                ms = elapsed(start)
                assert not result.is_error
                out = result.content[0].text.encode()
            else:
                extra = [] if name == "run_auto" else ["--request-id", rid]
                ms, out = await execute([*RMG, "--json", "run", name, "pwd", *extra])
            receipt = json.loads(out)
            assert receipt["state"] == "succeeded" and receipt["exit_code"] == 0
            assert receipt["output"] == PWD and receipt["request_id"]
            if name != "run_auto":
                assert receipt["request_id"] == rid
            return ms, len(out)

        async with manager(home, options):
            async with asyncio.timeout(120), compact_client(options) as mcp:
                await sample(SHELLS, 10, command, counts)
                await sample(("scp", "transfer", "mcp_transfer"), 5, upload, counts)

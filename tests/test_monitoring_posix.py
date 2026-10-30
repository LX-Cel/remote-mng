"""Execute the shipped read-only collector against owned Linux fixture files."""
import asyncio
import base64
import os
from pathlib import Path
import shutil

import asyncssh
import pytest
import telnetlib3

from remote_mng.core import Manager
from remote_mng.monitoring import build_probe, parse_probe, validate_settings


pytestmark = pytest.mark.skipif(os.name != "posix" or not Path("/proc/uptime").exists(), reason="Linux collector integration")


@pytest.fixture(params=["native", "busybox"])
def collector(request, tmp_path):
    env = {**os.environ, "HOME": str(tmp_path)}
    if request.param == "busybox":
        binary = os.environ.get("RMG_TEST_BUSYBOX") or shutil.which("busybox")
        if not binary:
            pytest.skip("Real BusyBox executable required")
        tools = tmp_path / "bin"
        tools.mkdir()
        (tools / "busybox").symlink_to(binary)
        env["PATH"] = str(tools)

    async def run(settings, cursors=None):
        process = await asyncio.create_subprocess_exec("/bin/sh", "-c", build_probe(settings, cursors or {}, "fixture_nonce"),
            env=env, cwd=tmp_path, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), 10)
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
        assert process.returncode == 0, stderr.decode()
        return parse_probe(stdout.decode(), "fixture_nonce")
    return run


@pytest.mark.parametrize("protocol", ["ssh", "telnet"])
async def test_real_shell_protocol_sampling(tmp_path, protocol):
    """Execute the actual shipped script through a protocol, with unlinked BusyBox applets."""
    binary = os.environ.get("RMG_TEST_BUSYBOX") or shutil.which("busybox")
    if not binary:
        pytest.skip("BusyBox fixture not available")
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "busybox").symlink_to(binary)
    env = {**os.environ, "HOME": str(tmp_path), "PATH": str(tools)}
    children, connections = set(), set()
    async def execute(command):
        child = await asyncio.create_subprocess_exec(binary, "sh", "-c", command, env=env, cwd=tmp_path,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        children.add(child)
        try:
            out, err = await asyncio.wait_for(child.communicate(), 10)
            return out, err, child.returncode
        finally:
            if child.returncode is None:
                child.kill()
                await child.wait()
            children.discard(child)
    class SSH(asyncssh.SSHServer):
        def begin_auth(self, username):
            return False
        def connection_made(self, connection):
            self.connection = connection
            connections.add(connection)
        def connection_lost(self, exc):
            connections.discard(self.connection)
    async def ssh(process):
        out, err, code = await execute(process.command)
        process.stdout.write(out.decode())
        process.stderr.write(err.decode())
        process.exit(code)
    async def telnet(reader, writer):
        writer.write(b"root# ")
        await writer.drain()
        data = b""
        try:
            async with asyncio.timeout(12):
                while not data.endswith(b'"$?"\r\n'):
                    part = await reader.read(4096)
                    if not part:
                        return
                    data += part
                    assert len(data) < 65536
                out, err, _ = await execute(data.decode().rstrip("\r\n"))
                writer.write(out + err)
                await writer.drain()
                await reader.read(1)
        finally:
            writer.close()
    if protocol == "ssh":
        key = asyncssh.generate_private_key("ssh-ed25519")
        server = await asyncssh.create_server(SSH, "127.0.0.1", 0, server_host_keys=[key], process_factory=ssh)
        port = server.get_port()
        known = tmp_path / "known_hosts"
        known.write_text(f"[127.0.0.1]:{port} {key.export_public_key().decode()}")
        cfg = {"protocol": "ssh", "host": "127.0.0.1", "port": port, "known_hosts": str(known), "username": "fixture", "client_keys": [], "ssh_config": [], "shell": "posix"}
    else:
        server = await telnetlib3.create_server("127.0.0.1", 0, shell=telnet, encoding=False, connect_maxwait=.1)
        cfg = {"protocol": "telnet", "host": "127.0.0.1", "port": server.sockets[0].getsockname()[1], "shell": "posix", "login_steps": [{"expect": "root# $"}]}
    manager = Manager(tmp_path / "home")
    watched = tmp_path / "config"
    watched.write_text("before")
    logfile = tmp_path / "operation.log"
    logfile.write_text("original\n")
    try:
        manager.config.put("board", cfg)
        manager.monitoring.configure("board", {"watch_paths": [str(watched)], "log_paths": [str(logfile)]})
        first = await manager.monitoring.refresh("board")
        assert first["snapshot"]["state"] == "online", first
        assert first["snapshot"]["files"][0]["fingerprint"].startswith("sha256:")
        watched.write_text("after")
        with logfile.open("a") as stream:
            stream.write("password=fixture-secret\n")
        await manager.monitoring.refresh("board")
        events = manager.monitoring.events("board")["events"]
        assert any(e["kind"] == "environment" for e in events)
        assert any(e["title"] == "password=[REDACTED]" for e in events)
    finally:
        await manager.close()
        server.close()
        await server.wait_closed()
        for connection in list(connections):
            connection.close()
        await asyncio.gather(*(c.wait_closed() for c in list(connections)))
        assert not children


async def test_readonly_files_logs_and_offsets(collector, tmp_path):
    watched = tmp_path / "configuration with spaces"
    log = tmp_path / "operation.log"
    watched.write_text("first configuration\n")
    log.write_text("one\ntwo\n")
    settings = validate_settings({"watch_paths": [str(watched)], "log_paths": [str(log)]})
    first = await collector(settings)
    assert first["boot_id"] and first["uptime"]
    assert first["file_0"].split()[1] == str(watched.stat().st_size)
    assert base64.b64decode(first["log_data_0"]) == b"one\ntwo\n"
    identity, start, end, _ = first["log_meta_0"].split("|")
    assert (start, end) == ("0", "8")
    with log.open("a") as stream:
        stream.write("three\n")
    second = await collector(settings, {str(log): {"identity": identity, "offset": int(end)}})
    assert base64.b64decode(second["log_data_0"]) == b"three\n"
    assert second["file_0"] == first["file_0"]
    assert watched.read_text() == "first configuration\n"


async def test_rotation_limits_and_shell_quoted_filename(collector, tmp_path):
    # A filename containing shell syntax must remain a literal filename.
    watched = tmp_path / "config'; touch INJECTED; '"
    watched.write_text("safe")
    log = tmp_path / "operation.log"
    log.write_bytes(b"line\n" * 5000)
    settings = validate_settings({"watch_paths": [str(watched), str(tmp_path / "absent")], "log_paths": [str(log)]})
    first = await collector(settings)
    assert not (tmp_path / "INJECTED").exists()
    assert first["file_0"].split()[1] == "4" and first["file_1"] == "unavailable"
    assert len(base64.b64decode(first["log_data_0"])) == 8192
    identity, _, end, gap = first["log_meta_0"].split("|")
    assert gap == "1"
    log.rename(tmp_path / "operation.old")
    log.write_text("after rotation\n")
    second = await collector(settings, {str(log): {"identity": identity, "offset": int(end)}})
    assert second["log_meta_0"].endswith("|1")
    assert base64.b64decode(second["log_data_0"]) == b"after rotation\n"


async def test_oversized_and_fifo_are_not_read(collector, tmp_path):
    big = tmp_path / "big"
    with big.open("wb") as stream:
        stream.truncate(20 * 1024 * 1024)
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    settings = validate_settings({"watch_paths": [str(big), str(fifo)], "log_paths": [str(fifo)]})
    result = await collector(settings)
    assert result["file_0"] == result["file_1"] == result["log_status_0"] == "unavailable"

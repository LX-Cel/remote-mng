"""Count SSH authentications on actual loopback transports; no command is executed by a host shell."""
import asyncio
from contextlib import asynccontextmanager
import re

import asyncssh
import pytest
import telnetlib3

from remote_mng import transports
from remote_mng.core import Manager
from remote_mng.errors import RemoteError


class Endpoint:
    def __init__(self):
        self.users = []
        self.connections = []
        self.commands = []
        self.sftp_users = []
        self.drop_health = False
        self.prompt = "fixture# "
        self.forward_to = None

    async def process(self, process):
        command = process.command
        if command is None:
            # Each PTY has a fresh prompt. A management prompt must never receive a shell probe.
            process.stdout.write(self.prompt)
            try:
                async for line in process.stdin:
                    if not line:
                        break
                    self.commands.append(line.rstrip())
            finally:
                process.close()
            return
        if command.startswith("rmg_probe="):
            name = "shell"
            nonce = re.search(r"rmg_probe=([0-9a-f]+)", command)[1]
            reply = f"__RMG_SHELL_{nonce}__\n"
        elif command.endswith(" probe"):
            name, reply = "helper", "protocol\t1\nsupported\ttrue\nstorage_protocol\t1\nlog_rotation\ttrue\n"
        elif command.endswith(" health"):
            name, reply = "storage", "free_bytes\t2147483648\n"
        elif "helper_present" in command:
            name = "environment"
            reply = "shell\tposix\nlinux\ttrue\nmissing_tools\t\nhelper_present\ttrue\nhelper_directory_writable\ttrue\n"
        else:
            raise AssertionError("Unexpected command in loopback fixture")
        self.commands.append(name)
        if self.drop_health and name == "storage":
            process.get_extra_info("connection").abort()
            return
        process.stdout.write(reply)
        process.exit(0)


@asynccontextmanager
async def server(tmp_path, label):
    endpoint = Endpoint()
    key = asyncssh.generate_private_key("ssh-ed25519")

    class Login(asyncssh.SSHServer):
        def begin_auth(self, username):
            endpoint.users.append(username)
            return False

        def connection_made(self, conn):
            endpoint.connections.append(conn)

        def connection_requested(self, dest_host, dest_port, orig_host, orig_port):
            return (dest_host, dest_port) == endpoint.forward_to

    def sftp(channel):
        endpoint.sftp_users.append(channel.get_extra_info("username"))
        return asyncssh.SFTPServer(channel, chroot=str(tmp_path))

    listener = await asyncssh.create_server(Login, "127.0.0.1", 0, server_host_keys=[key],
                                            process_factory=endpoint.process, sftp_factory=sftp)
    port = listener.get_port()
    known = tmp_path / (label + "-known_hosts")
    known.write_text(f"[127.0.0.1]:{port} {key.export_public_key().decode()}", encoding="ascii")
    endpoint.config = {"protocol": "ssh", "host": "127.0.0.1", "port": port, "username": "terminal",
                       "known_hosts": str(known), "client_keys": [], "ssh_config": [], "shell": "posix"}
    try:
        yield endpoint
    finally:
        listener.close()
        await listener.wait_closed()
        for connection in endpoint.connections:
            connection.close()
            await connection.wait_closed()


@pytest.mark.parametrize("file_account", [None, "terminal", "files"])
async def test_complete_inspection_handshake_count_and_cleanup(tmp_path, file_account):
    async with server(tmp_path, "ssh") as endpoint:
        manager = Manager(tmp_path / "state")
        target = dict(endpoint.config)
        if file_account:
            target["transfer"] = {"username": file_account}
        manager.config.put("board", target)
        try:
            report = await manager.target_inspect("board")
            assert report["job_ready"] and report["state"] == "ready"
            assert endpoint.users == (["terminal", "files"] if file_account == "files" else ["terminal"])
            assert endpoint.commands == ["shell", "environment", "helper", "storage"]
            assert endpoint.sftp_users == [file_account or "terminal"]
            for conn in endpoint.connections:
                await asyncio.wait_for(conn.wait_closed(), 2)
            # A later inspection must authenticate again.
            await manager.target_inspect("board")
            assert len(endpoint.connections) == (4 if file_account == "files" else 2)
        finally:
            await manager.close()


async def test_connection_loss_during_helper_does_not_reconnect_or_replay(tmp_path):
    async with server(tmp_path, "drop") as endpoint:
        endpoint.drop_health = True
        manager = Manager(tmp_path / "state")
        manager.config.put("board", endpoint.config)
        try:
            report = await manager.target_inspect("board")
            assert not report["job_ready"] and report["state"] == "needs_attention"
            assert any(c["name"] == "sftp" and c["state"] == "warning" for c in report["checks"])
            assert endpoint.users == ["terminal"] and endpoint.commands.count("storage") == 1
        finally:
            await manager.close()


async def test_file_route_stays_independent_and_does_not_use_terminal_trust(tmp_path):
    async with server(tmp_path, "terminal") as terminal, server(tmp_path, "files") as files:
        target = {**terminal.config, "transfer": {"host": "127.0.0.1", "port": files.config["port"],
                                                  "known_hosts": terminal.config["known_hosts"]}}
        manager = Manager(tmp_path / "state")
        try:
            manager.config.put("board", target)
            report = await manager.target_inspect("board")
            sftp = next(c for c in report["checks"] if c["name"] == "sftp")
            assert sftp["state"] == "warning" and sftp["diagnostic"]["stage"] == "host_key"
            assert len(terminal.connections) == len(files.connections) == 1
            assert not terminal.sftp_users and not files.users
        finally:
            await manager.close()


async def test_telnet_management_and_file_login_remain_separate(tmp_path):
    received = []

    async def telnet(reader, writer):
        try:
            writer.write("iBMC:/>")
            await writer.drain()
            received.append((await reader.readline()).strip())
            writer.write("Product Name: Huawei iBMC\r\niBMC:/>")
            await writer.drain()
        finally:
            writer.close()

    listener = await telnetlib3.create_server("127.0.0.1", 0, shell=telnet, connect_maxwait=.1)
    try:
        async with server(tmp_path, "files") as files:
            manager = Manager(tmp_path / "state")
            target = {"protocol": "telnet", "host": "127.0.0.1", "port": listener.sockets[0].getsockname()[1],
                      "shell": "unknown", "transfer": {k: v for k, v in files.config.items() if k not in {"protocol", "shell"}}}
            target["transfer"]["username"] = "files"
            try:
                manager.config.put("board", target)
                report = await manager.target_inspect("board")
                assert report["connection"]["protocol"] == "telnet" and received == ["ipmcget -d version"]
                assert files.users == files.sftp_users == ["files"] and files.commands == []
            finally:
                await manager.close()
    finally:
        listener.close()
        await listener.wait_closed()


async def test_same_account_and_address_with_distinct_file_jump_uses_configured_route(tmp_path):
    async with server(tmp_path, "board") as board, server(tmp_path, "jump") as jump:
        jump.forward_to = ("127.0.0.1", board.config["port"])
        manager = Manager(tmp_path / "state")
        manager.config.put("board", {**board.config, "transfer": {"jump": jump.config}})
        try:
            report = await manager.target_inspect("board")
            assert report["state"] == "ready"
            assert jump.users == ["terminal"] and board.users == ["terminal", "terminal"]
            assert not jump.sftp_users and board.sftp_users == ["terminal"]
            for connection in [*jump.connections, *board.connections]:
                await asyncio.wait_for(connection.wait_closed(), 2)
        finally:
            await manager.close()


async def test_ssh_auto_reattests_new_pty_and_child_task_has_own_connection(tmp_path):
    async with server(tmp_path, "ssh") as ssh:
        target = {**ssh.config, "shell": "auto"}
        async with transports.diagnostic_ssh(target):
            first = await transports.open_terminal(target)
            assert (await first.read()) == "fixture# "
            await first.close()
            ssh.prompt = "CTP> "
            with pytest.raises(RemoteError) as err:
                await transports.run_command(target, "unused", timeout=1)
            assert err.value.code == "shell_not_confirmed" and not ssh.commands
            assert len(ssh.connections) == 1

            async def separate_task():
                async with transports.ssh_connection(target):
                    pass

            await asyncio.create_task(separate_task())
            assert len(ssh.connections) == 2
        for conn in ssh.connections:
            await asyncio.wait_for(conn.wait_closed(), 2)

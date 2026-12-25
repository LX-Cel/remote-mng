"""Hold one real SSH connection open while its peer stops receiving packets."""

import asyncio
from contextlib import asynccontextmanager

import asyncssh


@asynccontextmanager
async def stalled_ssh(client, root):
    shells = []
    channels = []
    first_columns = []
    paused = asyncio.Event()
    peers = set()

    class Shell(asyncssh.SSHServerSession):
        def connection_made(self, channel):
            self.channel = channel
            self.received = []

        def pty_requested(self, *args):
            return True

        def shell_requested(self):
            shells.append(self.received)
            channels.append(self.channel)
            return True

        def session_started(self):
            self.channel.write(f"\x1b[38;2;25;218;177;48;2;14;27;44mREADY {len(shells)}>\x1b[0m ")

        def data_received(self, data, datatype):
            if not self.received:
                first_columns.append(self.channel.get_terminal_size()[0])
            self.received.append(data)
            if "!" in data:
                paused.set()
                self.channel.write("PAUSED>")
            elif data == "@":
                self.channel.write(
                    "".join(f"日志 {n:05d} 终端回显 01234567890123456789012345\r\n" for n in range(12000))
                )
            elif data == "+":
                channels[-1].write("后台新增内容\r\n")
                self.channel.write("sent")
            else:
                if "~" in data:
                    channels[1].close()
                self.channel.write(data)

    class Server(asyncssh.SSHServer):
        def begin_auth(self, username):
            return False

        def session_requested(self):
            return Shell()

    async def relay(reader, writer):
        peers.add(writer)
        first = not shells
        remote, upstream = await asyncio.open_connection("127.0.0.1", server.get_port())
        peers.add(upstream)

        async def copy(source, destination, outgoing=False):
            try:
                while chunk := await source.read(65536):
                    if not (first and outgoing and paused.is_set()):
                        destination.write(chunk)
                        await destination.drain()
            except ConnectionError:
                pass
            finally:
                destination.close()

        try:
            await asyncio.gather(copy(reader, upstream, True), copy(remote, writer))
        finally:
            peers.difference_update((writer, upstream))

    def verify():
        assert paused.is_set()
        assert first_columns[1] > 80, (
            "The first input must use the browser width even if the resize request stalls"
        )
        assert ["".join(parts) for parts in shells] == [
            "helloabcdefghijklmnopqrstuvwxyz A!",
            "renewedback",
            "secondxagain~safe+",
            "independent",
            "other",
            "recovered",
            "rightboardresumed@live",
        ], "Input must be delivered exactly once to the selected shell. A recovered shell must start empty."

    key = asyncssh.generate_private_key("ssh-ed25519")
    async with asyncssh.create_server(
        Server, "127.0.0.1", 0, server_host_keys=[key], line_editor=False
    ) as server:
        proxy = await asyncio.start_server(relay, "127.0.0.1", 0)
        try:
            port = proxy.sockets[0].getsockname()[1]
            ssh = root / ".ssh"
            ssh.mkdir(exist_ok=True)
            (ssh / "config").write_text(
                f"Host spare-board\n  HostName 127.0.0.1\n  Port {port}\n  User fixture\n", encoding="utf-8"
            )
            known = ssh / "known_hosts"
            known.write_text(f"[127.0.0.1]:{port} {key.export_public_key().decode()}", encoding="ascii")
            await client.call(
                "target.put",
                {
                    "name": "reliability-pty",
                    "config": {
                        "host": "127.0.0.1",
                        "port": port,
                        "known_hosts": str(known),
                        "ssh_config": [],
                        "client_keys": [],
                        "username": "fixture",
                    },
                },
            )
            yield verify
        finally:
            proxy.close()
            for peer in tuple(peers):
                peer.close()
            await proxy.wait_closed()

"""SSH loopback with two interactive channels and one observed, controllable command."""
import asyncio
from contextlib import asynccontextmanager

import asyncssh

from smoke_files_release import LoopbackSSH


@asynccontextmanager
async def activity_device(client, root):
    marker = "RMG_ACTIVITY_ONCE"
    release = root / "finish-command"
    deliveries = []

    async def process(channel):
        if channel.command == marker:
            deliveries.append(marker)
            channel.stdout.write("received activity marker\n")
            # The browser releases this command after observing the same live ID.
            while not release.exists() and not channel.is_closing():
                await asyncio.sleep(0.05)
        elif channel.command is None:
            channel.stdout.write("fixture# ")
            while True:
                try:
                    await channel.stdin.read()
                    break
                except asyncssh.TerminalSizeChanged:
                    # The live console continues to size the PTY while auxiliary views are open.
                    continue
        channel.exit(0)

    key = asyncssh.generate_private_key("ssh-ed25519")
    async with await asyncssh.create_server(LoopbackSSH, "127.0.0.1", 0, server_host_keys=[key],
                                             process_factory=process) as server:
        hosts = root / "known_hosts"
        hosts.write_text(f"[127.0.0.1]:{server.get_port()} {key.export_public_key().decode()}", encoding="ascii")
        await client.call("target.put", {"name": "sessions-loopback", "config": {
            "protocol": "ssh", "host": "127.0.0.1", "port": server.get_port(), "username": "tester",
            "known_hosts": str(hosts), "client_keys": [], "ssh_config": [], "allowed_actions": ["session", "exec", "check"]}})
        try:
            yield marker, release, deliveries
        finally:
            release.touch()

"""Two independent receivers capture exactly which endpoint got each browser command."""
import asyncio
import json
from contextlib import AsyncExitStack, asynccontextmanager
from functools import partial

import asyncssh


@asynccontextmanager
async def terminal_intents(client, root, env, binary):
    streams = {}
    peers = set()

    async def receive(stream, reader, writer):
        peers.add(writer)
        try:
            writer.write(b"intent fixture ready\r\nfixture# ")
            await writer.drain()
            while chunk := await reader.read(4096):
                stream.extend(chunk)
        finally:
            peers.discard(writer)
            writer.close()

    async with AsyncExitStack() as stack:
        devices = {}
        for name in ("board-a", "board-b"):
            streams[name] = bytearray()
            server = await stack.enter_async_context(
                await asyncio.start_server(partial(receive, streams[name]), "127.0.0.1", 0))
            devices[name] = {"protocol": "telnet", "shell": "unknown", "host": "127.0.0.1",
                             "port": server.sockets[0].getsockname()[1], "allowed_actions": ["check", "session"]}
            await client.call("target.put", {"name": name, "config": devices[name]})
        await client.call("target.put", {"name": "changing-board", "config": devices["board-a"]})
        # Display-only loopback entries force both a scrolling list and a
        # wrapping endpoint. Only board-a and board-b receive commands.
        for index in range(6):
            await client.call("target.put", {
                "name": f"rack-{'a' * 44}-{index}",
                "config": {**devices["board-b"], "host": "0000:0000:0000:0000:0000:0000:0000:0001"},
            })
        env["RMG_REPLACEMENT_CONFIG"] = json.dumps(devices["board-b"])
        env["RMG_SMOKE_CLI"] = str(binary)

        key = asyncssh.generate_private_key("ssh-ed25519")
        reject = await stack.enter_async_context(
            await asyncssh.create_server(asyncssh.SSHServer, "127.0.0.1", 0, server_host_keys=[key]))
        known_hosts = root / "known_hosts"
        known_hosts.write_text(f"[127.0.0.1]:{reject.get_port()} {key.export_public_key().decode()}", encoding="ascii")
        await client.call("target.put", {"name": "denied", "config": {
            "host": "127.0.0.1", "port": reject.get_port(), "protocol": "ssh", "username": "fixture",
            "known_hosts": str(known_hosts), "allowed_actions": ["check", "session"]}})

        def verify():
            markers = (b"INTENT_ONLY_A", b"INTENT_ONLY_B", b"INTENT_STALE")
            observed = {name: [data.count(m) for m in markers] for name, data in streams.items()}
            assert observed == {"board-a": [1, 0, 0], "board-b": [0, 1, 0]}, observed
            print("Browser command delivery [A, B, stale]:", observed, flush=True)
        try:
            yield verify
        finally:
            for writer in tuple(peers):
                writer.close()


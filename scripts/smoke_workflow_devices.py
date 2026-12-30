"""Two isolated SSH/SFTP endpoints for the workflow recovery browser journey."""
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
import json

import asyncssh

from smoke_files_release import LoopbackSSH


@asynccontextmanager
async def workflow_devices(client, root):
    dev, lab = root / "compiler", root / "receiver"
    (dev / "opt").mkdir(parents=True)
    (lab / "drop").mkdir(parents=True)
    (lab / "drop/ctp.tgz").write_bytes(b"previous package")
    ledger = root / "workflow-commands.json"
    disconnect = root / "lose-transfer-receipt"
    close_screen = root / "close-workflow-screen"
    commands = []

    def record(host, command):
        commands.append([host, command])
        ledger.write_text(json.dumps(commands), encoding="utf-8")

    class ReceiverFiles(asyncssh.SFTPServer):
        def published(self, newpath):
            record("receiver", "publish " + newpath.decode())
            if disconnect.exists():
                disconnect.unlink()
                self.connection.abort()

        def rename(self, oldpath, newpath):
            super().rename(oldpath, newpath)
            self.published(newpath)

        def posix_rename(self, oldpath, newpath):
            super().posix_rename(oldpath, newpath)
            self.published(newpath)

    async def compile(process):
        if process.command == "build-ctp":
            record("compiler", process.command)
            (dev / "opt/ctp.tgz").write_bytes(f"build-{len(commands)}".encode())
            process.exit(0)
        else:
            process.exit(127)

    async def terminal(process):
        process.stdout.write("workflow-fixture> ")
        command = (await process.stdin.readline()).strip()
        if command not in ("show-workflow-screen", "show-workflow-shell"):
            process.exit(127)
            return
        cols, rows, _, _ = process.term_size
        if command == "show-workflow-screen":
            process.stdout.write(
                f"\x1b[?1049h\x1b[2J\x1b[HWORKFLOW SCREEN {cols}x{rows}"
                f"\x1b[{rows};{cols}H#\x1b[H"
            )
            while not close_screen.exists() and not process.is_closing():
                await asyncio.sleep(0.05)
            if not process.is_closing():
                process.exit(0)
            return
        process.stdout.write(
            "\r\nworkflow history> \r\x1b[K\x1b]0;workflow fixture\x07\r\n"
            f"WORKFLOW SHELL {cols}x{rows} " + "x" * 78 + " TAIL-ONE-LINE\r\nworkflow-fixture> "
        )
        while True:
            try:
                await process.stdin.read()
                break
            except asyncssh.TerminalSizeChanged:
                continue
        process.exit(0)

    async def deploy(process):
        command = process.command
        if command is None:
            await terminal(process)
            return
        if command == "uname -a":
            process.stdout.write("Linux test-receiver\n")
            process.exit(0)
            return
        if command in {"unpack-ctp", "unpack-fixed", "load-ctp"}:
            record("receiver", command)
        if command == "unpack-ctp":
            process.stderr.write("tar: archive header is invalid\n")
            process.exit(2)
        elif command in {"unpack-fixed", "load-ctp"}:
            process.exit(0)
        else:
            process.exit(127)

    async with AsyncExitStack() as stack:
        for name, directory, handler in (("compiler", dev, compile), ("receiver", lab, deploy)):
            key = asyncssh.generate_private_key("ssh-ed25519")
            file_server = ReceiverFiles if name == "receiver" else asyncssh.SFTPServer
            server = await stack.enter_async_context(await asyncssh.create_server(
                LoopbackSSH, "127.0.0.1", 0, server_host_keys=[key], process_factory=handler,
                sftp_factory=lambda channel, d=directory, cls=file_server: cls(channel, chroot=str(d))))
            hosts = directory / "known_hosts"
            hosts.write_text(f"[127.0.0.1]:{server.get_port()} {key.export_public_key().decode()}", encoding="ascii")
            await client.call("target.put", {"name": name, "config": {
                "protocol": "ssh", "host": "127.0.0.1", "port": server.get_port(), "username": "tester",
                "shell": "posix", "known_hosts": str(hosts), "client_keys": [], "ssh_config": [],
                "allowed_actions": ["exec", "transfer"] + (["session", "job"] if name == "receiver" else []),
                "connect_timeout": 5}})
        yield {"RMG_WORKFLOW_LEDGER": str(ledger), "RMG_WORKFLOW_RECEIVED": str(lab / "drop/ctp.tgz"),
               "RMG_WORKFLOW_DROP_ACK": str(disconnect), "RMG_WORKFLOW_CLOSE_SCREEN": str(close_screen)}

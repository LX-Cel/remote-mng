"""Provide separate private SFTP directories for two browser test devices."""
import asyncio
import os
from pathlib import Path

import asyncssh

from smoke_files_release import LoopbackSSH


class FilesFixture(asyncssh.SFTPServer):
    """Hold one real relay at observable boundaries until Chromium sees each phase."""

    def __init__(self, channel, directory, gates):
        super().__init__(channel, chroot=str(directory))
        self.gates = gates
        self.target = channel.get_extra_info("username")

    async def _wait_for_browser(self, phase):
        gate = self.gates / phase
        for _ in range(400):
            if gate.is_file():
                return
            await asyncio.sleep(.05)
        raise asyncssh.SFTPFailure(f"Browser did not release the {phase} fixture")

    async def read(self, file_obj, offset, size):
        name = Path(os.fsdecode(file_obj.name)).name
        if self.target == "file-a" and name == "relay-package.bin":
            await self._wait_for_browser("reading")
        elif self.target == "file-b" and name.startswith("relay-package.bin.remote-mng-"):
            await self._wait_for_browser("verifying")
        return super().read(file_obj, offset, size)

    async def write(self, file_obj, offset, data):
        name = Path(os.fsdecode(file_obj.name)).name
        if self.target == "file-b" and name.startswith("relay-package.bin.remote-mng-"):
            await self._wait_for_browser("sending")
        return super().write(file_obj, offset, data)


async def start_file_fixture(client, root):
    directories = {"file-a": root / "file-device", "file-b": root / "other-file-device"}
    for directory in directories.values():
        (directory / "tmp").mkdir(parents=True)
    (directories["file-b"] / "incoming").mkdir()
    gates = root / "relay-gates"
    gates.mkdir()
    key = asyncssh.generate_private_key("ssh-ed25519")

    def sftp(channel):
        return FilesFixture(channel, directories[channel.get_extra_info("username")], gates)

    server = await asyncssh.create_server(
        LoopbackSSH, "127.0.0.1", 0, server_host_keys=[key], sftp_factory=sftp,
    )
    try:
        hosts = root / "known_hosts"
        hosts.write_text(f"[127.0.0.1]:{server.get_port()} {key.export_public_key().decode()}", encoding="utf-8")
        for target in directories:
            await client.call("target.put", {"name": target, "config": {
                "protocol": "ssh", "host": "127.0.0.1", "port": server.get_port(),
                "username": target, "known_hosts": str(hosts), "client_keys": [], "ssh_config": [],
                "allowed_actions": ["transfer"], "connect_timeout": 5,
            }})
        return server
    except BaseException:
        server.close()
        await server.wait_closed()
        raise

"""Provide a private SFTP directory for the browser upload recovery regression."""
import asyncssh

from smoke_files_release import LoopbackSSH


async def start_file_fixture(client, root):
    remote = root / "file-device"
    (remote / "tmp").mkdir(parents=True)
    key = asyncssh.generate_private_key("ssh-ed25519")
    server = await asyncssh.create_server(
        LoopbackSSH, "127.0.0.1", 0, server_host_keys=[key],
        sftp_factory=lambda channel: asyncssh.SFTPServer(channel, chroot=str(remote)),
    )
    try:
        hosts = root / "known_hosts"
        hosts.write_text(f"[127.0.0.1]:{server.get_port()} {key.export_public_key().decode()}", encoding="utf-8")
        for target in ("file-a", "file-b"):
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

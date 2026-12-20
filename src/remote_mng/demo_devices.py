"""Two disposable, key-only loopback SSH endpoints for the build and deployment demo."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
import os
from pathlib import Path
import re
import secrets
import stat

import asyncssh


_HOST = "127.0.0.1"
_USER = "demo"
_STAGE = re.compile(rb"/in/board\.pkg\.remote-mng-[a-f0-9]{32}\.partial")
_LIMIT = 1024


def _deny(*args, **kwargs):
    raise asyncssh.SFTPPermissionDenied("Only the demo package is available")


def _check(path, *, directory=False):
    info = path.lstat()
    if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1)):
        _deny()


class _Files(asyncssh.SFTPServer):
    """Only the loader accepts writes, via the normal SFTP staging and publish path."""

    def __init__(self, channel, root, folder):
        super().__init__(channel, chroot=str(root))
        self.root = root
        self.folder = b"/" + folder.encode("ascii")

    mkdir = rmdir = symlink = link = readlink = setstat = lsetstat = fsetstat = open56 = _deny

    def map_path(self, path):
        if path in (b"", b"."):
            path = b"/"
        if (path not in (b"/", self.folder, self.folder + b"/board.pkg")
                and not (self.folder == b"/in" and _STAGE.fullmatch(path))):
            _deny()
        _check(self.root, directory=True)
        if path != b"/":
            _check(self.root / self.folder[1:].decode(), directory=True)
        if path not in (b"/", self.folder):
            try:
                _check(self.root / path[1:].decode())
            except FileNotFoundError:
                pass
        return super().map_path(path)

    def open(self, path, pflags, attrs):
        if pflags != asyncssh.FXF_READ and not (
            _STAGE.fullmatch(path) and pflags == asyncssh.FXF_WRITE | asyncssh.FXF_CREAT | asyncssh.FXF_EXCL
        ):
            _deny()
        return super().open(path, pflags, attrs)

    def write(self, file_obj, offset, data):
        if offset + len(data) > _LIMIT:
            _deny()
        return super().write(file_obj, offset, data)

    def remove(self, path):
        if not _STAGE.fullmatch(path):
            _deny()
        return super().remove(path)

    def rename(self, oldpath, newpath):
        if not _STAGE.fullmatch(oldpath) or newpath != b"/in/board.pkg":
            _deny()
        return super().rename(oldpath, newpath)

    def posix_rename(self, oldpath, newpath):
        if not _STAGE.fullmatch(oldpath) or newpath != b"/in/board.pkg":
            _deny()
        return super().posix_rename(oldpath, newpath)


class _Server(asyncssh.SSHServer):
    def __init__(self, connections, public):
        self.connections = connections
        self.public = public

    def connection_made(self, conn):
        self.conn = conn
        self.connections.add(conn)

    def connection_lost(self, exc):
        self.connections.discard(self.conn)

    def public_key_auth_supported(self):
        return True

    def validate_public_key(self, username, key):
        return username == _USER and key == self.public


async def _disconnect(connections):
    pending = list(connections)
    for conn in pending:
        conn.abort()
    await asyncio.gather(*(conn.wait_closed() for conn in pending))


@asynccontextmanager
async def devices(directory: Path):
    """Provide target configurations for an empty, private directory owned by this demo."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    _check(directory, directory=True)
    if any(directory.iterdir()):
        raise ValueError("The demo needs an empty directory")
    directory = directory.resolve()
    build, loader = directory / "builder", directory / "loader"
    package = build / "out" / "board.pkg"
    received = loader / "in" / "board.pkg"
    latest = running = None

    def read(path):
        _check(path.parent.parent, directory=True)
        _check(path.parent, directory=True)
        _check(path)
        with path.open("rb") as stream:
            data = stream.read(_LIMIT + 1)
        if data != latest:
            raise ValueError("Wrong package")
        return data.splitlines()[0].decode("ascii")

    def compile_command(command):
        nonlocal latest
        if command == "build-demo":
            _check(build, directory=True)
            _check(package.parent, directory=True)
            data = b"demo-v2\n" + secrets.token_hex(16).encode() + b"\n"
            temporary = package.with_name("building")
            with temporary.open("xb") as output:
                output.write(data)
            temporary.replace(package)
            latest = data
            return "Built /out/board.pkg"
        if command == "read-build-id":
            return read(package)
        return None

    def load_command(command):
        nonlocal running
        if command in ("load-demo /in/board.pkg", "load-stale /in/board.pkg"):
            version = read(received)
            running = "demo-v1" if command.startswith("load-stale ") else version
            return "Loaded /in/board.pkg"
        if command == "read-running-id":
            if running is None:
                raise ValueError("No package running")
            return running
        return None

    targets = {}
    async with AsyncExitStack() as stack:
        for name, root, folder, command in (
            ("demo-build", build, "out", compile_command),
            ("demo-loader", loader, "in", load_command),
        ):
            (root / folder).mkdir(mode=0o700, parents=True)
            peers = set()
            host = asyncssh.generate_private_key("ssh-ed25519")
            client = asyncssh.generate_private_key("ssh-ed25519")
            private = directory / (name + ".key")
            hosts = directory / (name + ".known_hosts")
            with os.fdopen(os.open(private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as keyfile:
                stack.callback(private.unlink, missing_ok=True)
                keyfile.write(client.export_private_key())

            async def process(channel, execute=command):
                try:
                    result = execute(channel.command)
                except (OSError, ValueError, asyncssh.SFTPError):
                    channel.stderr.write("Build and transfer the current package before loading it.\n")
                    channel.exit(1)
                    return
                if result is None:
                    channel.stderr.write("Unsupported demo command.\n")
                    channel.exit(127)
                    return
                channel.stdout.write(result + "\n")
                channel.exit(0)

            server = await asyncssh.create_server(
                lambda public=client.convert_to_public(), peers=peers: _Server(peers, public), _HOST, 0,
                config=None, server_host_keys=[host], process_factory=process,
                sftp_factory=lambda channel, root=root, folder=folder: _Files(channel, root, folder),
                allow_pty=False, allow_scp=False, x11_forwarding=False, agent_forwarding=False,
                password_auth=False, kbdint_auth=False, host_based_auth=False, gss_auth=False, gss_kex=False,
            )
            # Python 3.12+ waits for accepted peers too. Close listeners and abort
            # active channels before waiting on the server's transport.
            stack.push_async_callback(server.wait_closed)
            stack.push_async_callback(_disconnect, peers)
            stack.callback(server.close)
            with hosts.open("xb") as stream:
                stream.write(f"[{_HOST}]:{server.get_port()} ".encode() + host.export_public_key())
            targets[name] = {"protocol": "ssh", "host": _HOST, "port": server.get_port(),
                             "username": _USER, "client_keys": [str(private)], "known_hosts": str(hosts),
                             "ssh_config": [], "shell": "posix", "allowed_actions": ["exec", "transfer"],
                             "connect_timeout": 5}
        yield targets

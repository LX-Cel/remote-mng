"""Console file browsing and bounded downloads share the existing SSH boundary."""
import asyncio
import hashlib
import json
from types import SimpleNamespace

import asyncssh
import pytest
import pytest_asyncio

from remote_mng import cli, transports
from remote_mng.core import Manager
from remote_mng.errors import RemoteError
from remote_mng.file_transfer import transfer_scp, transfer_sftp_file


class NoAuth(asyncssh.SSHServer):
    def begin_auth(self, username):
        return False


@pytest_asyncio.fixture
async def file_endpoint(tmp_path):
    root = tmp_path / "remote"
    root.mkdir()
    key = asyncssh.generate_private_key("ssh-ed25519")
    server = await asyncssh.create_server(
        NoAuth, "127.0.0.1", 0, server_host_keys=[key],
        sftp_factory=lambda channel: asyncssh.SFTPServer(channel, chroot=str(root)),
    )
    known = tmp_path / "known_hosts"
    known.write_text(f"[127.0.0.1]:{server.get_port()} {key.export_public_key().decode()}", encoding="utf-8")
    target = {"protocol": "ssh", "host": "127.0.0.1", "port": server.get_port(),
              "known_hosts": str(known), "username": "tester", "client_keys": [], "ssh_config": []}
    try:
        yield target, root
    finally:
        server.close()
        await server.wait_closed()


async def test_real_sftp_directory_and_verified_download(file_endpoint, tmp_path):
    target, root = file_endpoint
    (root / "packages").mkdir()
    payload = b"package payload\x00" * 300
    (root / "packages" / "中文 build.bin").write_bytes(payload)
    listing = await transports.list_remote_files(target, "/packages/")
    assert listing["path"] == "/packages"
    assert listing["parent"] == "/"
    assert listing["truncated"] is False
    assert listing["entries"][0]["name"] == "中文 build.bin"
    assert listing["entries"][0]["kind"] == "file"
    destination = tmp_path / "download.bin"
    result = await transports.transfer(target, str(destination), "/packages/中文 build.bin",
                                       direction="download", max_bytes=len(payload))
    assert destination.read_bytes() == payload
    assert result["sha256"] == hashlib.sha256(payload).hexdigest()
    assert result["verification"] == "sha256"


async def test_telnet_browses_explicit_ssh_file_route(file_endpoint):
    target, root = file_endpoint
    (root / "hello").write_text("hi", encoding="utf-8")
    result = await transports.list_remote_files({"protocol": "telnet", "host": "unused", "transfer": target})
    assert result["entries"][0]["name"] == "hello"
    with pytest.raises(RemoteError, match="Telnet has no file channel"):
        await transports.list_remote_files({"protocol": "telnet", "host": "unused"})


async def test_real_oversize_download_never_publishes_or_leaves_partial(file_endpoint, tmp_path):
    target, root = file_endpoint
    (root / "large").write_bytes(b"x" * 200)
    destination = tmp_path / "download"
    with pytest.raises(RemoteError) as error:
        await transports.transfer(target, str(destination), "/large", direction="download", max_bytes=100)
    assert error.value.code == "file_too_large"
    assert not destination.exists()
    assert not list(tmp_path.glob("download*.partial"))


async def test_missing_directory_and_regular_file_are_clear(file_endpoint):
    target, root = file_endpoint
    (root / "file").write_text("x", encoding="utf-8")
    with pytest.raises(RemoteError) as error:
        await transports.list_remote_files(target, "/missing")
    assert error.value.code == "not_found"
    with pytest.raises(RemoteError) as error:
        await transports.list_remote_files(target, "/file")
    assert error.value.code == "unsafe_path"


@pytest.mark.parametrize("path", ["relative", "", None, "/bad\nname", "/bad\rname", "/bad\x00name", "/" + "a" * 4096])
async def test_invalid_directory_never_connects(monkeypatch, path):
    async def connect(_):
        pytest.fail("invalid path connected")
    monkeypatch.setattr(transports, "connect_ssh", connect)
    with pytest.raises(RemoteError) as error:
        await transports.list_remote_files({}, path)
    assert error.value.code == "invalid_path"


class DirectoryClient:
    def __init__(self, entries, directory_type=asyncssh.FILEXFER_TYPE_DIRECTORY):
        self.entries = entries
        self.directory_type = directory_type
        self.visited = 0
        self.closed = False

    async def lstat(self, path):
        return SimpleNamespace(type=self.directory_type)

    async def scandir(self, path):
        for name, kind in self.entries:
            self.visited += 1
            yield SimpleNamespace(filename=name, attrs=SimpleNamespace(type=kind, size=7, mtime=123))

    def exit(self):
        self.closed = True


class FakeConnection:
    def __init__(self, sftp):
        self.sftp = sftp
        self.closed = False

    async def start_sftp_client(self):
        return self.sftp

    def close(self):
        self.closed = True

    def abort(self):
        pytest.fail("Directory fixture should close gracefully without abort")

    async def wait_closed(self):
        pass


def use_directory(monkeypatch, entries, directory_type=asyncssh.FILEXFER_TYPE_DIRECTORY):
    sftp = DirectoryClient(entries, directory_type)
    conn = FakeConnection(sftp)
    async def connect(_):
        return conn
    monkeypatch.setattr(transports, "connect_ssh", connect)
    return sftp, conn


async def test_listing_is_bounded_and_does_not_resolve_entries(monkeypatch):
    entries = [(".", 2), ("..", 2), ("<script>text</script>", 1)]
    # Slash is not a valid entry component even when a malicious server emits it.
    sftp, conn = use_directory(monkeypatch, entries)
    with pytest.raises(RemoteError) as error:
        await transports.list_remote_files({})
    assert error.value.code == "unsafe_path"
    assert sftp.closed and conn.closed
    entries = [(f"file-{i}", 1) for i in range(501)]
    sftp, _ = use_directory(monkeypatch, entries)
    result = await transports.list_remote_files({})
    assert result["truncated"] and len(result["entries"]) == 500
    assert sftp.visited == 501


async def test_symbols_are_display_data_and_symlinks_are_not_opened(monkeypatch):
    use_directory(monkeypatch, [("<img onerror=alert(1)>", 1), ("link", 3), ("directory", 2)])
    result = await transports.list_remote_files({})
    assert result["entries"][0]["kind"] == "directory"
    assert next(e for e in result["entries"] if e["name"] == "link")["kind"] == "symlink"
    assert next(e for e in result["entries"] if e["kind"] == "file")["name"] == "<img onerror=alert(1)>"
    sftp, _ = use_directory(monkeypatch, [], asyncssh.FILEXFER_TYPE_SYMLINK)
    with pytest.raises(RemoteError) as error:
        await transports.list_remote_files({}, "/link")
    assert error.value.code == "unsafe_path" and sftp.visited == 0


class BytesReader:
    def __init__(self, chunks):
        self.chunks = iter(chunks)

    async def read(self, size):
        return next(self.chunks, b"")

    async def close(self):
        pass


class GrowingFile:
    def __init__(self, *, second_read=False):
        self.opens = 0
        self.second_read = second_read

    async def lstat(self, path):
        return SimpleNamespace(type=asyncssh.FILEXFER_TYPE_REGULAR, size=None)

    async def open(self, path, mode):
        self.opens += 1
        if self.second_read and self.opens == 1:
            return BytesReader([b"1234"])
        return BytesReader([b"1234", b"56789"])


@pytest.mark.parametrize("during_verification", [False, True])
async def test_unknown_size_or_growth_is_bounded_before_publication(tmp_path, during_verification):
    destination = tmp_path / "out"
    with pytest.raises(RemoteError) as error:
        await transfer_sftp_file(GrowingFile(second_read=during_verification), destination,
                                    "/growing", "download", False, max_bytes=8)
    assert error.value.code == "file_too_large"
    assert not destination.exists()
    assert not list(tmp_path.glob("out*.partial"))


async def test_scp_size_change_aborts_and_cleans_partial(monkeypatch, tmp_path):
    class Connection:
        async def run(self, command, **kwargs):
            return SimpleNamespace(exit_status=0, stdout="4\n" if command.startswith("wc") else "")
    async def scp(source, destination, *, progress_handler, block_size):
        assert block_size <= 8
        destination.write_bytes(b"1234")
        progress_handler("source", "dest", 4, 1000)
    monkeypatch.setattr(asyncssh, "scp", scp)
    destination = tmp_path / "out"
    with pytest.raises(RemoteError) as error:
        await transfer_scp(Connection(), {}, destination, "/remote", "download", False, False, max_bytes=8)
    assert error.value.code == "file_too_large"
    assert not destination.exists() and not list(tmp_path.glob("out*.partial"))


@pytest.mark.parametrize("kwargs", [{"max_bytes": 0}, {"max_bytes": True}, {"max_bytes": 1, "recursive": True},
                                   {"max_bytes": 1, "resume": True}, {"max_bytes": 1, "direction": "upload"}])
async def test_bounded_options_reject_before_connect(monkeypatch, tmp_path, kwargs):
    async def connect(_):
        pytest.fail("invalid bounded request connected")
    monkeypatch.setattr(transports, "connect_ssh", connect)
    with pytest.raises(RemoteError):
        await transports.transfer({}, str(tmp_path / "out"), "/file", **{"direction": "download", **kwargs})


@pytest.mark.parametrize(("code", "details"), [
    ("credential_missing", {"client_key_index": 0}),
    ("authentication_failed", {}),
    ("vault_locked", {}),
    ("host_key_changed", {}),
])
async def test_repair_can_restore_the_actual_failed_directory_after_fingerprint_change(tmp_path, monkeypatch, code, details):
    manager = Manager(tmp_path / "home")
    manager.config.put("board", {"host": "board.invalid", "client_keys": ["original"]})
    visited = []

    async def listing(cfg, path):
        visited.append(path)
        if len(visited) == 2:
            raise RemoteError(code, "Repair file channel", dict(details))
        return {"path": path, "entries": []}

    monkeypatch.setattr(transports, "list_remote_files", listing)
    try:
        await manager.file_list("board", "/logs", remember=True)
        with pytest.raises(RemoteError) as missing:
            await manager.file_list("board", remember=True)
        assert missing.value.details["requested_directory"] == "/logs"
        manager.config.put("board", {"host": "board.invalid", "client_keys": ["moved"]})
        assert "last_directory" not in manager.file_endpoint("board")
        await manager.file_list("board", missing.value.details["requested_directory"], remember=True)
        assert visited == ["/logs"] * 3
    finally:
        await manager.close()


async def test_repair_never_returns_a_scrubbed_directory_as_a_real_path(tmp_path, monkeypatch):
    manager = Manager(tmp_path / "home")
    monkeypatch.setenv("RMG_TEMP_USER", "example-path-component")
    manager.config.put("board", {"host": "board.invalid", "password_env": "RMG_TEMP_USER"})

    async def listing(cfg, path):
        raise RemoteError("authentication_failed", "Credentials required")

    monkeypatch.setattr(transports, "list_remote_files", listing)
    try:
        with pytest.raises(RemoteError) as failed:
            await manager.file_list("board", "/home/example-path-component", remember=True)
        assert failed.value.details["requested_directory"] is None
        assert "example-path-component" not in str(failed.value.as_dict())
        assert "last_directory" not in manager.file_endpoint("board")
    finally:
        await manager.close()


async def test_slow_old_listing_cannot_overwrite_the_latest_browse_intent(tmp_path, monkeypatch):
    manager = Manager(tmp_path / "home")
    manager.config.put("lab", {"host": "lab.invalid"})
    entered, release = asyncio.Event(), asyncio.Event()

    async def listing(cfg, path):
        if path == "/old":
            entered.set()
            await release.wait()
        return {"path": path, "entries": [], "truncated": False}

    monkeypatch.setattr(transports, "list_remote_files", listing)
    old = asyncio.create_task(manager.file_list("lab", "/old", remember=True))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert (await manager.file_list("lab", "/new", remember=True))["path"] == "/new"
        release.set()
        assert (await old)["path"] == "/old"
        assert manager.file_endpoint("lab")["last_directory"] == "/new"
        assert (await manager.file_list("lab", remember=True))["path"] == "/new"
    finally:
        release.set()
        await asyncio.gather(old, return_exceptions=True)
        await manager.close()


async def test_resume_directory_only_falls_back_on_a_missing_implicit_location(tmp_path, monkeypatch):
    manager = Manager(tmp_path / "home")
    manager.config.put("lab", {"host": "lab.invalid"})
    seen = []
    failure = None

    async def listing(cfg, path):
        seen.append(path)
        if path != "/" and failure:
            raise RemoteError(failure, "unavailable")
        return {"path": path, "entries": [], "truncated": False}

    monkeypatch.setattr(transports, "list_remote_files", listing)
    try:
        assert (await manager.file_list("lab", remember=True))["path"] == "/tmp"
        await manager.file_list("lab", "/saved", remember=True)
        assert (await manager.file_list("lab"))["path"] == "/"
        assert (await manager.file_list("lab", remember=True))["path"] == "/saved"
        failure = "authentication_failed"
        with pytest.raises(RemoteError):
            await manager.file_list("lab", remember=True)
        failure = "not_found"
        with pytest.raises(RemoteError):
            await manager.file_list("lab", "/saved", remember=True)
        resumed = await manager.file_list("lab", remember=True)
        assert resumed["path"] == "/" and resumed["previous_directory_unavailable"]
        assert seen == ["/tmp", "/saved", "/", "/saved", "/saved", "/saved", "/saved", "/"]
        assert manager.file_endpoint("lab")["last_directory"] == "/"
    finally:
        await manager.close()


async def test_remember_only_successful_directories_for_the_reviewed_binding(tmp_path, monkeypatch):
    manager = Manager(tmp_path / "home")
    manager.config.put("board", {"host": "first.invalid"})
    async def listing(cfg, path):
        if path == "/blocked":
            raise RemoteError("not_found", "missing")
        return {"path": path, "entries": [], "truncated": False}
    monkeypatch.setattr(transports, "list_remote_files", listing)
    assert "last_directory" not in manager.file_endpoint("board")
    await manager.dispatch("file.list", {"target": "board", "path": "/work/验证", "remember": True})
    await manager.dispatch("file.list", {"target": "board", "path": "/scripts"})
    with pytest.raises(RemoteError):
        await manager.file_list("board", "/blocked", remember=True)
    assert manager.file_endpoint("board")["last_directory"] == "/work/验证"
    assert (await manager.console.administration.state())["targets"][0]["file_endpoint"]["last_directory"] == "/work/验证"
    manager.config.put("board", {"host": "second.invalid"})
    assert "last_directory" not in manager.file_endpoint("board")
    await manager.close()


async def test_core_listing_respects_transfer_permission_and_skips_mutation_guard(tmp_path, monkeypatch):
    manager = Manager(tmp_path / "home")
    manager.config.put("board", {"protocol": "ssh", "host": "example.invalid", "allowed_actions": ["transfer"]})
    async def listing(cfg, path):
        assert cfg["host"] == "example.invalid"
        return {"path": path, "entries": [], "truncated": False}
    monkeypatch.setattr(transports, "list_remote_files", listing)
    monkeypatch.setattr(manager.testing, "guard_target", lambda *_: pytest.fail("read-only listing used mutation guard"))
    assert (await manager.dispatch("file.list", {"target": "board", "path": "/tmp"}))["path"] == "/tmp"
    manager.config.put("denied", {"protocol": "ssh", "host": "example.invalid", "allowed_actions": ["exec"]})
    with pytest.raises(RemoteError) as error:
        await manager.dispatch("file.list", {"target": "denied"})
    assert error.value.code == "action_denied"


def test_cli_file_list_routes_without_transfer_arguments(monkeypatch, capsys):
    calls = []
    class Client:
        def __init__(self, **kwargs):
            pass
        async def call(self, method, params):
            calls.append((method, params))
            return {"path": params["path"], "entries": [], "truncated": False}
    monkeypatch.setattr(cli, "Client", Client)
    assert cli.main(["file", "list", "board", "/tmp", "--json"]) == 0
    assert calls == [("file.list", {"target": "board", "path": "/tmp"})]
    assert json.loads(capsys.readouterr().out)["path"] == "/tmp"

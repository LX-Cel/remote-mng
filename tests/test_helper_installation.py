"""Exercise installed helper behavior, including filesystem publication failures."""

import asyncio
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import asyncssh
import pytest

from remote_mng.errors import RemoteError
from remote_mng.jobs import HELPER_NAME, JobClient


async def local_shell(target, command, timeout=30):
    proc = await asyncio.create_subprocess_exec(
        "/bin/sh", "-c", command, env={**os.environ, "HOME": target["test_home"]},
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout)
    return {"stdout": stdout.decode(), "stderr": stderr.decode(), "exit_code": proc.returncode}


@pytest.fixture
def shell_home():
    if os.name != "posix" or not Path("/proc/sys/kernel/random/boot_id").is_file():
        pytest.skip("Actual Linux helper shell runs on Linux/WSL")
    with tempfile.TemporaryDirectory(prefix="rmg-helper-install-") as directory:
        with patch("remote_mng.jobs.run_command", local_shell):
            yield Path(directory)


async def test_default_helper_install_then_fresh_client_inspect_and_storage(shell_home):
    target = {"test_home": str(shell_home)}
    result = await JobClient(target).install()
    assert result["installed"] is True
    assert result["verified"] is True
    installed = shell_home / ".local/share/remote-mng" / HELPER_NAME
    assert installed.is_file()
    assert result["resolved_helper_dir"] == str(installed.parent)
    assert result["helper_path"] == str(installed)
    current = JobClient(target)
    assert (await current.inspect())["supported"] is True
    health = await current.health()
    assert health["free_bytes"] > 0 and health["space_ready"] is True
    assert health["resolved_helper_dir"] == str(installed.parent)


async def test_existing_directory_cannot_be_reported_as_installed_helper(shell_home):
    helper_root = shell_home / "component"
    destination = helper_root / HELPER_NAME
    destination.mkdir(parents=True)
    target = {"test_home": str(shell_home), "helper_dir": str(helper_root)}
    with pytest.raises(RemoteError) as failure:
        await JobClient(target).install()
    assert failure.value.code == "helper_path_conflict"
    assert failure.value.details["helper_path"] == str(destination)
    assert destination.is_dir() and list(destination.iterdir()) == []
    assert list(helper_root.glob(".helper-*")) == []


@pytest.mark.parametrize("obstacle", ["directory_link", "fifo"])
async def test_helper_publication_preserves_non_file_obstacles(shell_home, obstacle):
    helper_root = shell_home / "component"
    helper_root.mkdir()
    destination = helper_root / HELPER_NAME
    if obstacle == "directory_link":
        other = shell_home / "unrelated"
        other.mkdir()
        (other / "preserve").write_text("untouched")
        destination.symlink_to(other, target_is_directory=True)
    else:
        os.mkfifo(destination)
    with pytest.raises(RemoteError) as failure:
        await JobClient({"test_home": str(shell_home), "helper_dir": str(helper_root)}).install()
    assert failure.value.code == "helper_path_conflict"
    if obstacle == "directory_link":
        assert destination.is_symlink()
        assert [p.name for p in other.iterdir()] == ["preserve"]
    else:
        assert destination.is_fifo()
    assert list(helper_root.glob(".helper-*")) == []


@pytest.mark.parametrize("configured", [None, "~/中文 space's/helper"])
async def test_actual_ssh_install_check_and_update_keep_job_records(tmp_path, configured):
    if os.name != "posix" or not Path("/proc/sys/kernel/random/boot_id").is_file():
        pytest.skip("Loopback SSH executes actual Linux helper on Linux/WSL")

    class NoAuthServer(asyncssh.SSHServer):
        def begin_auth(self, username):
            return False

    with tempfile.TemporaryDirectory(prefix="rmg-helper-ssh-") as directory:
        home = Path(directory)
        commands = []

        async def handle(process):
            commands.append(process.command)
            result = await local_shell({"test_home": str(home)}, process.command)
            process.stdout.write(result["stdout"])
            process.stderr.write(result["stderr"])
            process.exit(result["exit_code"])

        key = asyncssh.generate_private_key("ssh-ed25519")
        server = await asyncssh.create_server(NoAuthServer, "127.0.0.1", 0,
                                             server_host_keys=[key], process_factory=handle)
        try:
            known_hosts = tmp_path / "known_hosts"
            port = server.get_port()
            known_hosts.write_text(f"[127.0.0.1]:{port} {key.export_public_key().decode()}")
            target = {"protocol": "ssh", "host": "127.0.0.1", "port": port,
                      "username": "fixture", "known_hosts": str(known_hosts),
                      "client_keys": [], "ssh_config": [], "connect_timeout": 3}
            if configured is not None:
                target["helper_dir"] = configured
            result = await JobClient(target).install()
            assert result["installed"] is True and result["verified"] is True
            helper_root = home / (configured[2:] if configured else ".local/share/remote-mng")
            assert result["resolved_helper_dir"] == str(helper_root)
            assert (await JobClient(target).inspect())["supported"] is True
            assert (await JobClient(target).health())["free_bytes"] > 0
            record = helper_root / "jobs" / "historical-evidence"
            record.write_text("preserve this evidence")
            await JobClient(target).install()
            assert record.read_text() == "preserve this evidence"
            assert (await JobClient(target).health())["helper_path"] == str(helper_root / HELPER_NAME)
            # Each fresh client confirms the shell before sending helper code.
            assert len(commands) == 10
            assert list(helper_root.glob(".helper-*")) == []
        finally:
            server.close()
            await server.wait_closed()

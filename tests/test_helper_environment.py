"""Minimal embedded-shell failures must be specific and must not run an installer."""
import asyncio
import os
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from remote_mng.errors import RemoteError
from remote_mng.jobs import JobClient


async def test_restricted_cli_receives_only_a_short_shell_probe(monkeypatch):
    command = AsyncMock(return_value={"exit_code": 1, "stdout": "Invalid command\n", "stderr": ""})
    monkeypatch.setattr("remote_mng.jobs.run_command", command)
    with pytest.raises(RemoteError) as failure:
        await JobClient({"shell": "posix"}).install()
    assert failure.value.code == "helper_shell_required"
    assert command.await_count == 1
    sent = command.await_args.args[1]
    assert len(sent) < 200 and "mkdir" not in sent and "job-helper" not in sent


async def test_declared_application_terminal_receives_no_shell_text(monkeypatch):
    command = AsyncMock(side_effect=AssertionError("Never send shell text to an application CLI"))
    monkeypatch.setattr("remote_mng.jobs.run_command", command)
    with pytest.raises(RemoteError) as failure:
        await JobClient({"shell": "unknown"}).install()
    assert failure.value.code == "helper_shell_required"
    command.assert_not_awaited()


async def test_shell_probe_does_not_accept_terminal_echo(monkeypatch):
    async def echo_only(target, command, timeout=30):
        return {"stdout": command + "\n", "stderr": "", "exit_code": 0}

    monkeypatch.setattr("remote_mng.jobs.run_command", echo_only)
    with pytest.raises(RemoteError) as failure:
        await JobClient({"shell": "posix"}).health()
    assert failure.value.code == "helper_shell_required"


async def test_shell_probe_transport_failure_keeps_original_error_and_no_job_evidence(monkeypatch):
    command = AsyncMock(side_effect=RemoteError("authentication_failed", "Denied"))
    monkeypatch.setattr("remote_mng.jobs.run_command", command)
    with pytest.raises(RemoteError) as failure:
        await JobClient({"shell": "posix"}).start("must-not-run", job_id="known-id")
    assert failure.value.code == "authentication_failed"
    assert failure.value.details["business_input"] == "not_sent"
    assert "no job command was executed" in failure.value.details["recovery"]
    assert command.await_count == 1


@pytest.fixture
def actual_shell(monkeypatch):
    if os.name != "posix" or not Path("/proc/sys/kernel/random/boot_id").is_file():
        pytest.skip("Actual embedded Linux shell checks run on Linux/WSL")
    calls = []

    async def execute(target, command, timeout=30):
        calls.append(command)
        environment = dict(os.environ)
        environment.pop("HOME", None)
        if "test_home" in target:
            environment["HOME"] = target["test_home"]
        if "test_path" in target:
            environment["PATH"] = target["test_path"]
        process = await asyncio.create_subprocess_exec(
            "/bin/sh", "-c", command, env=environment,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout)
        return {"stdout": stdout.decode(), "stderr": stderr.decode(), "exit_code": process.returncode}

    monkeypatch.setattr("remote_mng.jobs.run_command", execute)
    return calls


@pytest.mark.parametrize("home", [None, "relative/home"])
async def test_home_missing_or_relative_is_not_expanded_into_wrong_root(actual_shell, home):
    target = {} if home is None else {"test_home": home}
    # Inspect is intentionally read-only: the old bug points missing HOME at /.
    with pytest.raises(RemoteError) as failure:
        await JobClient(target).inspect()
    assert failure.value.code == "helper_home_unavailable"


async def test_read_only_storage_failure_is_actionable_and_no_fallback(actual_shell):
    target = {"helper_dir": "/proc/remote-mng-must-not-create"}
    with pytest.raises(RemoteError) as failure:
        await JobClient(target).install()
    assert failure.value.code == "helper_directory_unwritable"
    assert failure.value.details["helper_dir"] == target["helper_dir"]
    assert "helper_dir" in failure.value.details["advice"]
    assert not Path(target["helper_dir"]).exists()


async def test_absolute_directory_does_not_require_home(actual_shell):
    with tempfile.TemporaryDirectory(prefix="rmg-no-home-") as directory:
        client = JobClient({"helper_dir": directory})
        installed = await client.install()
        assert installed["installed"] is True
        assert (await client.health())["space_ready"] is True


async def test_environment_inspection_does_not_create_configured_directory(actual_shell):
    with tempfile.TemporaryDirectory(prefix="rmg-inspection-") as directory:
        destination = Path(directory) / "not-created"
        result = await JobClient({"helper_dir": str(destination)}).environment()
        assert result["shell"] == "posix"
        assert result["linux"] is True
        assert result["missing_tools"] == []
        assert not result.get("helper_present")
        assert not destination.exists()


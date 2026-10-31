"""Actual Linux/BusyBox storage failures and explicit recovery over Telnet."""
import asyncio
import os
import shutil
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

import telnetlib3

from remote_mng import transports
from remote_mng.config import Target
from remote_mng.errors import RemoteError
from remote_mng.jobs import JobClient


@pytest.fixture
async def storage_telnet(request, monkeypatch):
    if os.name != "posix" or not Path("/proc/sys/kernel/random/boot_id").is_file():
        pytest.skip("Actual Linux/WSL shell storage fixture")
    runtime = getattr(request, "param", "native")
    writers, tasks, calls = set(), set(), []
    with tempfile.TemporaryDirectory(prefix="rmg-storage-recovery-") as folder:
        root = Path(folder)
        home = root / "readonly-home"
        home.mkdir(mode=0o500)
        # chmod cannot restrict uid 0. /proc is an immutable storage target even
        # for a root CI runner; never mount/remount or modify another account.
        login_home = str(home) if os.geteuid() != 0 else "/proc"
        path = "/usr/bin:/bin"
        shell = ["/bin/sh"]
        if runtime == "busybox":
            binary = os.environ.get("RMG_TEST_BUSYBOX") or shutil.which("busybox")
            if not binary or not Path(binary).is_file():
                pytest.skip("Set RMG_TEST_BUSYBOX to an actual BusyBox binary")
            bin_dir = root / "bin"
            bin_dir.mkdir()
            (bin_dir / "busybox").symlink_to(binary)
            path = str(bin_dir)
            shell = [binary, "sh"]
        environment = {**os.environ, "HOME": login_home, "PATH": path}

        async def connection(reader, writer):
            task = asyncio.current_task()
            tasks.add(task)
            writers.add(writer)
            child = await asyncio.create_subprocess_exec(
                *shell, env=environment, cwd=root, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            )

            async def output():
                while data := await child.stdout.read(4096):
                    writer.write(data.decode(errors="replace").replace("\n", "\r\n"))
                    await writer.drain()

            outgoing = asyncio.create_task(output())
            try:
                writer.write("openUBMC-like storage fixture\r\nroot@bmc:~# ")
                await writer.drain()
                while line := await reader.readline():
                    writer.write(line)
                    await writer.drain()
                    child.stdin.write(line.replace("\r\n", "\n").encode())
                    await child.stdin.drain()
            finally:
                child.stdin.close()
                try:
                    await asyncio.wait_for(child.wait(), 3)
                except TimeoutError:
                    child.kill()
                    await child.wait()
                outgoing.cancel()
                await asyncio.gather(outgoing, return_exceptions=True)
                writer.close()
                writers.discard(writer)
                tasks.discard(task)

        server = await telnetlib3.create_server(
            "127.0.0.1", 0, shell=connection, encoding="utf-8", connect_maxwait=.1,
        )
        target = Target(protocol="telnet", host="127.0.0.1", port=server.sockets[0].getsockname()[1],
                        transfer={"host": "127.0.0.1", "port": 9, "username": "Administrator"}).model_dump(exclude_none=True)
        connect_ssh = AsyncMock(side_effect=AssertionError("Helper must use the Telnet shell, never the independent transfer account"))
        monkeypatch.setattr(transports, "connect_ssh", connect_ssh)

        async def record(target, command, timeout=30, **kwargs):
            calls.append({"target": target, "command": command})
            return await transports.run_command(target, command, timeout=timeout, **kwargs)

        monkeypatch.setattr("remote_mng.jobs.run_command", record)
        try:
            yield target, root, login_home, calls, connect_ssh
        finally:
            server.close()
            await server.wait_closed()
            for writer in list(writers):
                writer.close()
            if tasks:
                await asyncio.wait_for(asyncio.gather(*list(tasks), return_exceptions=True), 5)
            home.chmod(0o700)


@pytest.mark.parametrize("storage_telnet", ["native", "busybox"], indirect=True)
async def test_readonly_home_install_failure_uses_telnet_not_transfer_account(storage_telnet):
    target, root, login_home, calls, connect_ssh = storage_telnet
    with pytest.raises(RemoteError) as failure:
        await JobClient(target).install()
    assert failure.value.code == "helper_directory_unwritable"
    assert failure.value.details["helper_dir"] == "~/.local/share/remote-mng"
    assert not (Path(login_home) / ".local/share/remote-mng").exists()
    assert not (root / "selected-helper").exists()
    assert any("job-helper-v1.sh" in call["command"] for call in calls)
    assert all(call["target"]["protocol"] == "telnet" for call in calls)
    connect_ssh.assert_not_awaited()
    details = failure.value.details
    assert details["execution"]["protocol"] == "telnet"
    assert details["execution"]["uid"] == os.geteuid()
    assert details["execution"]["home"] == login_home
    assert details["resolved_helper_dir"] == str(Path(login_home) / ".local/share/remote-mng")
    assert details["phase"] == "create_directory"
    assert "mkdir" in details["remote_diagnostic"], "Telnet's merged stderr must remain available"


@pytest.mark.parametrize("storage_telnet", ["native", "busybox"], indirect=True)
async def test_explicit_writable_directory_recovers_without_switching_accounts(storage_telnet):
    target, root, _, _, connect_ssh = storage_telnet
    selected = root / "selected-helper"
    # A separate client represents an explicit new directory choice. No target
    # mutation or automatic fallback is allowed after the original failure.
    recovered = JobClient({**target, "helper_dir": str(selected)})
    assert (await recovered.install())["verified"]
    health = await recovered.health()
    assert health["space_ready"]
    assert health["resolved_helper_dir"] == str(selected)
    assert target["helper_dir"] == "~/.local/share/remote-mng"
    assert selected.joinpath("job-helper-v1.sh").is_file()
    connect_ssh.assert_not_awaited()


@pytest.mark.parametrize("storage_telnet", ["native", "busybox"], indirect=True)
@pytest.mark.parametrize("unsafe", ["symlink", "group_writable", "world_writable"])
async def test_install_refuses_unsafe_existing_helper_directory(storage_telnet, unsafe):
    target, root, _, _, connect_ssh = storage_telnet
    actual = root / "unrelated-directory"
    actual.mkdir(mode=0o700)
    preserved = actual / "preserve.txt"
    preserved.write_text("unrelated user file", encoding="utf-8")
    selected = actual
    if unsafe == "symlink":
        selected = root / "linked-helper"
        selected.symlink_to(actual, target_is_directory=True)
    else:
        actual.chmod(0o770 if unsafe == "group_writable" else 0o707)
    with pytest.raises(RemoteError) as error:
        await JobClient({**target, "helper_dir": str(selected)}).install()
    assert error.value.code == "helper_directory_unsafe"
    assert error.value.details["reason"] == ("unsafe_symlink" if unsafe == "symlink" else "unsafe_permissions")
    assert preserved.read_text() == "unrelated user file"
    assert not actual.joinpath("job-helper-v1.sh").exists()
    assert not actual.joinpath("jobs").exists()
    connect_ssh.assert_not_awaited()


@pytest.mark.parametrize("storage_telnet", ["native", "busybox"], indirect=True)
async def test_install_refuses_directory_owned_by_other_uid(storage_telnet):
    if os.geteuid() != 0:
        pytest.skip("Owner mismatch exercised by an isolated root test process")
    target, root, _, _, connect_ssh = storage_telnet
    selected = root / "other-owner"
    selected.mkdir(mode=0o700)
    os.chown(selected, 65534, 65534)
    try:
        with pytest.raises(RemoteError) as error:
            await JobClient({**target, "helper_dir": str(selected)}).install()
        assert error.value.code == "helper_directory_unsafe"
        assert error.value.details["reason"] == "unsafe_owner"
        candidate = (await JobClient(target).storage(paths=[str(selected)]))["candidates"][0]
        assert candidate["writable"] is False and candidate["reason"] == "unsafe_owner"
        assert not selected.joinpath("job-helper-v1.sh").exists()
        assert not selected.joinpath("jobs").exists()
        connect_ssh.assert_not_awaited()
    finally:
        os.chown(selected, os.getuid(), os.getgid())


@pytest.mark.parametrize("storage_telnet", ["native", "busybox"], indirect=True)
async def test_storage_probe_reports_current_identity_and_cleans_write_probes(storage_telnet):
    import pwd

    target, root, login_home, _, connect_ssh = storage_telnet
    selected = root / "not-created" / "helper"
    readonly = str(Path(login_home) / ".local/share/remote-mng")
    before = sorted(str(path.relative_to(root)) for path in root.rglob("*"))
    report = await JobClient(target).storage(paths=[readonly, str(selected)])
    assert report["configured_directory"] == "~/.local/share/remote-mng"
    assert report["execution"]["protocol"] == "telnet"
    assert report["execution"]["uid"] == os.geteuid()
    assert report["execution"]["username"] == pwd.getpwuid(os.geteuid()).pw_name
    assert report["execution"]["home"] == login_home
    assert report["execution"]["configured_username"] is None
    candidates = {candidate["resolved_path"]: candidate for candidate in report["candidates"]}
    assert len(candidates) == 2
    assert candidates[readonly]["writable"] is False
    assert candidates[readonly]["history_status"] == "absent"
    assert candidates[readonly]["reason"] in {"permission_denied", "read_only_filesystem", "write_probe_failed"}
    assert candidates[str(selected)]["writable"] is True
    assert candidates[str(selected)]["persistence"] == "volatile"
    assert candidates[str(selected)]["reason"] == "writable"
    assert not selected.exists()
    assert before == sorted(str(path.relative_to(root)) for path in root.rglob("*"))
    connect_ssh.assert_not_awaited()


@pytest.mark.parametrize("storage_telnet", ["native", "busybox"], indirect=True)
@pytest.mark.parametrize("unsafe", ["symlink", "group_writable", "world_writable"])
async def test_storage_probe_refuses_unsafe_candidates_without_writing(storage_telnet, unsafe):
    target, root, _, _, _ = storage_telnet
    actual = root / "unsafe"
    actual.mkdir(mode=0o700)
    selected = actual
    if unsafe == "symlink":
        selected = root / "linked"
        selected.symlink_to(actual, target_is_directory=True)
    else:
        actual.chmod(0o770 if unsafe == "group_writable" else 0o707)
    report = await JobClient(target).storage(paths=[str(selected)])
    assert len(report["candidates"]) == 1
    candidate = report["candidates"][0]
    assert candidate["writable"] is False
    assert candidate["reason"] == ("unsafe_symlink" if unsafe == "symlink" else "unsafe_permissions")
    assert list(actual.iterdir()) == []


@pytest.mark.parametrize("storage_telnet", ["native", "busybox"], indirect=True)
async def test_storage_probe_observes_existing_history_without_modifying_it(storage_telnet):
    target, root, _, _, _ = storage_telnet
    selected = root / "original-helper"
    jobs = selected / "jobs" / "old-job"
    jobs.mkdir(parents=True)
    helper = selected / "job-helper-v1.sh"
    helper.write_text("untouched helper", encoding="utf-8")
    output = jobs / "stdout"
    output.write_text("preserved old output", encoding="utf-8")
    report = await JobClient(target).storage(paths=[str(selected)])
    candidate = report["candidates"][0]
    assert candidate["existing_helper"] is True
    assert candidate["existing_jobs"] is True
    assert candidate["history_status"] == "present"
    assert helper.read_text() == "untouched helper"
    assert output.read_text() == "preserved old output"
    assert sorted(path.relative_to(selected).as_posix() for path in selected.rglob("*")) == [
        "job-helper-v1.sh", "jobs", "jobs/old-job", "jobs/old-job/stdout",
    ]


@pytest.mark.parametrize("storage_telnet", ["native", "busybox"], indirect=True)
@pytest.mark.parametrize("location", ["ancestor", "jobs"])
async def test_install_and_probe_reject_redirected_owned_path_without_touching_destination(storage_telnet, location):
    target, root, _, _, _ = storage_telnet
    unrelated = root / "unrelated"
    unrelated.mkdir(mode=0o700)
    if location == "ancestor":
        linked = root / "linked-parent"
        linked.symlink_to(unrelated, target_is_directory=True)
        selected = linked / "helper"
    else:
        selected = root / "helper"
        selected.mkdir(mode=0o700)
        (selected / "jobs").symlink_to(unrelated, target_is_directory=True)
    candidate = (await JobClient(target).storage(paths=[str(selected)]))["candidates"][0]
    assert candidate["writable"] is False and candidate["reason"] == "unsafe_symlink"
    if location == "jobs":
        assert candidate["history_status"] == "unknown"
    with pytest.raises(RemoteError) as error:
        await JobClient({**target, "helper_dir": str(selected)}).install()
    assert error.value.code == "helper_directory_unsafe"
    assert error.value.details["reason"] == "unsafe_symlink"
    assert list(unrelated.iterdir()) == []


@pytest.mark.parametrize("storage_telnet", ["native", "busybox"], indirect=True)
@pytest.mark.parametrize("change", ["uid", "home", "directory"])
async def test_install_revalidates_reviewed_identity_and_directory_before_any_write(storage_telnet, change):
    target, root, _, _, connect_ssh = storage_telnet
    selected = root / "reviewed-helper"
    report = await JobClient(target).storage(paths=[str(selected)])
    expected = dict(report["execution"])
    directory = str(selected)
    if change == "uid":
        expected["uid"] = expected["uid"] + 1
    elif change == "home":
        expected["home"] = "/different-reviewed-home"
    else:
        directory = str(root / "different-reviewed-directory")
    with pytest.raises(RemoteError) as error:
        await JobClient({**target, "helper_dir": str(selected)}).install(
            expected_execution=expected, expected_directory=directory,
        )
    assert error.value.code == "helper_storage_identity_changed"
    assert error.value.details["phase"] == "verify_identity"
    assert not selected.exists(), "Identity/path mismatch must be rejected before mkdir or payload writes"
    assert not Path(directory).exists()
    connect_ssh.assert_not_awaited()


@pytest.mark.parametrize("storage_telnet", ["native", "busybox"], indirect=True)
async def test_unreadable_jobs_directory_is_unknown_not_empty(storage_telnet):
    if os.geteuid() == 0:
        pytest.skip("Root bypasses this controlled mode permission failure")
    target, root, _, _, _ = storage_telnet
    selected = root / "protected-history"
    jobs = selected / "jobs"
    jobs.mkdir(parents=True)
    old = jobs / "keep-old-job"
    old.write_text("previous job evidence", encoding="utf-8")
    jobs.chmod(0)
    try:
        candidate = (await JobClient(target).storage(paths=[str(selected)]))["candidates"][0]
        assert candidate["history_status"] == "unknown"
    finally:
        jobs.chmod(0o700)
    assert old.read_text() == "previous job evidence"

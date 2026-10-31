"""Real BusyBox shell coverage for the embedded helper runtime and storage."""

import asyncio
import os
import shlex
import shutil
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from remote_mng.errors import RemoteError
from remote_mng.jobs import JobClient, _runtime_script


_SYSTEM_BUSYBOX_CANDIDATES = (
    "/bin/busybox /usr/bin/busybox /sbin/busybox /usr/sbin/busybox /opt/debug/busybox"
)


def isolated_runtime_script(system_root):
    """Control executable discovery without changing the runtime's behavior.

    PATH alone is insufficient: a CI host may have a complete /usr/bin/busybox,
    which correctly repairs the deliberately broken applets in negative cases.
    Redirect only the fixed absolute candidate paths to a temporary filesystem.
    Initial discovery, per-tool fallback and optional diagnostic discovery all
    retain their real logic.
    """
    runtime = _runtime_script()
    assert runtime.count(_SYSTEM_BUSYBOX_CANDIDATES) == 3, "Update fixture discovery boundary when runtime candidates change"
    candidates = " ".join(
        shlex.quote(str(system_root / candidate.lstrip("/")))
        for candidate in _SYSTEM_BUSYBOX_CANDIDATES.split()
    )
    return runtime.replace(_SYSTEM_BUSYBOX_CANDIDATES, candidates)


@pytest.fixture
async def busybox_home():
    if os.name != "posix" or not Path("/proc/sys/kernel/random/boot_id").exists():
        pytest.skip("Linux/WSL BusyBox fixture")
    binary = os.environ.get("RMG_TEST_BUSYBOX") or shutil.which("busybox")
    if not binary or not Path(binary).is_file():
        pytest.skip("Set RMG_TEST_BUSYBOX to an existing BusyBox binary")
    with tempfile.TemporaryDirectory(prefix="rmg-busybox-") as directory:
        home = Path(directory)
        bin_dir = home / "bin"
        bin_dir.mkdir()
        # Installation now checks directory ownership/mode. These applets are
        # optional for existing jobs, but are available in this full BusyBox.
        required = "sh setsid cat mkdir mv chmod date sleep tail head wc base64 tr dd mkfifo rm df du awk id stat rmdir"
        for applet in required.split():
            (bin_dir / applet).symlink_to(binary)

        async def run(target, command, timeout=30):
            proc = await asyncio.create_subprocess_exec(
                "/bin/sh", "-c", command,
                env={**os.environ, "HOME": str(home), "PATH": str(bin_dir)},
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout)
            return {"stdout": stdout.decode(), "stderr": stderr.decode(), "exit_code": proc.returncode}

        with patch("remote_mng.jobs.run_command", run), patch(
            "remote_mng.jobs._runtime_script",
            lambda: isolated_runtime_script(home / "system"),
        ):
            yield home, bin_dir, binary, JobClient({"helper_dir": str(home / "helper")})


def replace_applet(bin_dir, binary, name, body):
    # Ubuntu static ash enables standalone applets, which bypass PATH wrappers.
    # Use the system POSIX shell for deliberately reduced applet builds while
    # baseline tests execute real BusyBox ash and every external tool is BusyBox.
    shell = bin_dir / "sh"
    shell.unlink()
    shell.symlink_to("/bin/sh")
    executable = bin_dir / name
    executable.unlink()
    executable.write_text(f"#!{binary} sh\n" + body)
    executable.chmod(0o700)


async def finish(client, identity):
    for _ in range(100):
        status = await client.status(identity)
        if status["state"] in {"succeeded", "failed"}:
            return status
        await asyncio.sleep(0.05)
    raise AssertionError(f"BusyBox job did not finish: {status}")


async def test_busybox_install_health_and_detached_job(busybox_home):
    home, bin_dir, binary, client = busybox_home
    assert (await client.install())["installed"]
    assert (await client.health())["space_ready"]
    await client.start("printf first; sleep 0.2; printf second", job_id="survive")
    # Each call uses a new ash process, just like separate SSH exec channels.
    reconnected = JobClient(client.target)
    assert (await finish(reconnected, "survive"))["state"] == "succeeded"
    assert (await reconnected.logs("survive"))["data"] == "firstsecond"


async def test_busybox_df_without_posix_option_falls_back(busybox_home):
    home, bin_dir, binary, client = busybox_home
    replace_applet(bin_dir, binary, "df", f'case "$1" in *P*) exit 1;; esac\nexec "{binary}" df "$@"\n')
    await client.install()
    assert (await client.health())["free_bytes"] > 0


async def test_busybox_wrapped_df_device_name_and_large_capacity(busybox_home):
    home, bin_dir, binary, client = busybox_home
    replace_applet(bin_dir, binary, "df", "printf 'Filesystem 1K-blocks Used Available Use%% Mounted on\\n/dev/mapper/a-very-long-device-name\\n 20000000 1000000 19000000 5%% /\\n'\n")
    await client.install()
    assert (await client.health())["free_bytes"] == 19000000 * 1024


async def test_busybox_df_failure_is_not_hidden_by_parser(busybox_home):
    home, bin_dir, binary, client = busybox_home
    await client.install()
    replace_applet(bin_dir, binary, "df", "printf 'Filesystem 1K-blocks Used Available Use%% Mounted on\\n/dev/example 1000 100 900 10%% /\\n'\nexit 1\n")
    with pytest.raises(RemoteError) as error:
        await client.health()
    assert error.value.code == "storage_unknown"


async def test_busybox_probe_rejects_unsupported_head_bytes(busybox_home):
    home, bin_dir, binary, client = busybox_home
    replace_applet(bin_dir, binary, "head", f'case "$1" in -c) exit 1;; esac\nexec "{binary}" head "$@"\n')
    with pytest.raises(RemoteError) as error:
        await client.install()
    assert error.value.code == "unsupported_tool"
    assert "head" in error.value.message
    assert not (home / "helper/job-helper-v1.sh").exists()


async def test_busybox_probe_rejects_broken_encoder(busybox_home):
    home, bin_dir, binary, client = busybox_home
    replace_applet(bin_dir, binary, "base64", "cat > /dev/null\nprintf 'bad-encoding'\n")
    with pytest.raises(RemoteError) as error:
        await client.install()
    assert error.value.code == "unsupported_tool"
    assert "base64" in error.value.message
    assert not (home / "helper/job-helper-v1.sh").exists()


async def test_busybox_du_failure_is_not_hidden_by_parser(busybox_home):
    home, bin_dir, binary, client = busybox_home
    await client.install()
    replace_applet(bin_dir, binary, "du", "printf '4\\t/jobs\\n'\nexit 1\n")
    with pytest.raises(RemoteError) as error:
        await client.health()
    assert error.value.code == "storage_unknown"


async def test_busybox_integer_only_sleep_keeps_job_recoverable(busybox_home):
    home, bin_dir, binary, client = busybox_home
    replace_applet(bin_dir, binary, "sleep", f'case "$1" in *.*) exit 1;; esac\nexec "{binary}" sleep "$@"\n')
    await client.install()
    result = await client.start("printf before; sleep 2; printf after", job_id="integer-sleep")
    assert result["state"] in {"running", "succeeded"}
    assert (await finish(JobClient(client.target), "integer-sleep"))["state"] == "succeeded"
    assert (await client.logs("integer-sleep"))["data"] == "beforeafter"


async def test_busybox_byte_tool_failure_even_after_output_rejects_install(busybox_home):
    home, bin_dir, binary, client = busybox_home
    replace_applet(bin_dir, binary, "base64", "cat > /dev/null\nprintf cm1n\nexit 1\n")
    with pytest.raises(RemoteError) as error:
        await client.install()
    assert error.value.code == "unsupported_tool"
    assert "base64" in error.value.message


async def test_busybox_only_binary_without_applet_links_runs_detached_job(busybox_home):
    home, bin_dir, binary, client = busybox_home
    for executable in bin_dir.iterdir():
        executable.unlink()
    (bin_dir / "busybox").symlink_to(binary)
    assert (await client.install())["installed"]
    assert (await client.health())["space_ready"]
    result = await client.start("printf no-links; sleep 0.2; printf recovered", job_id="no-applet-links")
    assert result["state"] in {"running", "succeeded"}
    assert (await finish(JobClient(client.target), "no-applet-links"))["state"] == "succeeded"
    assert (await client.logs("no-applet-links"))["data"] == "no-linksrecovered"


async def test_busybox_replaces_existing_but_trimmed_native_head(busybox_home):
    home, bin_dir, binary, client = busybox_home
    replace_applet(bin_dir, binary, "head", f'case "$1" in -c) exit 1;; esac\nexec "{binary}" head "$@"\n')
    (bin_dir / "busybox").symlink_to(binary)
    assert (await client.install())["installed"]
    assert (await client.health())["space_ready"]
    await client.start("printf abcdef", job_id="trimmed-head")
    assert (await finish(JobClient(client.target), "trimmed-head"))["state"] == "succeeded"
    logs = await client.logs("trimmed-head", offset=2, limit=3)
    assert logs["data"] == "cde"
    assert logs["next_offset"] == 5


async def test_busybox_without_applet_links_can_cancel_owned_job(busybox_home):
    home, bin_dir, binary, client = busybox_home
    for executable in bin_dir.iterdir():
        executable.unlink()
    (bin_dir / "busybox").symlink_to(binary)
    await client.install()
    result = await client.start("sleep 10", job_id="cancel-no-links")
    assert result["state"] == "running"
    cancelled = await JobClient(client.target).cancel("cancel-no-links")
    assert cancelled["cancel_requested"] is True
    finished = await finish(client, "cancel-no-links")
    assert finished["state"] == "failed" and finished["exit_code"] != 0


async def test_busybox_probe_rejects_setsid_without_process_isolation(busybox_home):
    home, bin_dir, binary, client = busybox_home
    replace_applet(bin_dir, binary, "setsid", 'exit 0\n')
    with pytest.raises(RemoteError) as error:
        await client.install()
    assert error.value.code == "unsupported_tool"
    assert "setsid" in error.value.message
    assert not (home / "helper/job-helper-v1.sh").exists()


async def test_busybox_can_replace_nonworking_setsid(busybox_home):
    home, bin_dir, binary, client = busybox_home
    replace_applet(bin_dir, binary, "setsid", 'exit 0\n')
    (bin_dir / "busybox").symlink_to(binary)
    await client.install()
    await client.start("printf isolated", job_id="fallback-setsid")
    assert (await finish(client, "fallback-setsid"))["state"] == "succeeded"
    assert (await client.logs("fallback-setsid"))["data"] == "isolated"


async def test_collector_dependency_failure_still_opens_and_drains_fifo(busybox_home):
    home, bin_dir, binary, client = busybox_home
    await client.install()
    job = home / "helper/jobs/failed-collector"
    job.mkdir()
    fifo = job / "stdout.pipe"
    os.mkfifo(fifo)
    replace_applet(bin_dir, binary, "head", "exit 1\n")
    environment = {**os.environ, "HOME": str(home), "PATH": str(bin_dir)}
    collector = await asyncio.create_subprocess_exec(
        "/bin/sh", str(home / "helper/job-helper-v1.sh"), str(home / "helper"),
        "_collect", "failed-collector", "stdout", "4096", env=environment,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    producer = await asyncio.create_subprocess_exec(
        "/bin/sh", "-c", 'printf payload > "$1"', "fixture", str(fifo), env=environment,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        await asyncio.wait_for(asyncio.gather(collector.communicate(), producer.communicate()), 3)
        assert collector.returncode == 1
        assert producer.returncode == 0
        assert (job / "log-incomplete").exists()
    finally:
        for process in (collector, producer):
            if process.returncode is None:
                process.kill()
                await process.wait()


@pytest.mark.parametrize("tool", ["df", "du"])
async def test_busybox_can_replace_unusable_storage_applet(busybox_home, tool):
    home, bin_dir, binary, client = busybox_home
    replace_applet(bin_dir, binary, tool, "exit 1\n")
    (bin_dir / "busybox").symlink_to(binary)
    await client.install()
    health = await client.health()
    assert health["free_bytes"] > 0 and health["used_bytes"] >= 0
    assert health["runtime_mode"] == "busybox_fallback"


async def test_job_with_collector_only_dependency_failure_finishes_without_hanging(busybox_home):
    home, bin_dir, binary, client = busybox_home
    replace_applet(bin_dir, binary, "head", (
        'parent=$(tr "\\000" " " < "/proc/$PPID/cmdline")\n'
        'case "$parent" in *_collect*) exit 1;; esac\n'
        f'exec "{binary}" head "$@"\n'
    ))
    await client.install()
    await client.start("printf reached; printf error >&2", job_id="collector-tools-changed")
    status = await finish(client, "collector-tools-changed")
    assert status["state"] == "succeeded" and status["exit_code"] == 0
    assert status["log_incomplete"] is True
    assert status["logs_draining"] is False


@pytest.mark.parametrize("available", [False, True], ids=["no-system-busybox", "system-busybox"])
async def test_absolute_busybox_discovery_uses_fixture_system_only(busybox_home, available):
    home, bin_dir, binary, client = busybox_home
    replace_applet(bin_dir, binary, "head", "exit 1\n")
    # Model /usr/bin/busybox without installing, renaming, or removing anything
    # on the actual host. It is intentionally absent from the fixture PATH.
    candidate = home / "system/usr/bin/busybox"
    assert not (bin_dir / "busybox").exists()
    if not available:
        with pytest.raises(RemoteError) as error:
            await client.install()
        assert error.value.code == "unsupported_tool"
        assert "head" in error.value.message
        assert not (home / "helper/job-helper-v1.sh").exists()
        return
    candidate.parent.mkdir(parents=True)
    candidate.symlink_to(binary)
    installed = await client.install()
    assert installed["installed"] and installed["busybox_path"] == str(candidate)
    health = await client.health()
    assert health["space_ready"] and health["busybox_path"] == str(candidate)
    await client.start("printf absolute-fallback", job_id="system-busybox")
    reconnected = JobClient(client.target)
    assert (await finish(reconnected, "system-busybox"))["state"] == "succeeded"
    assert (await reconnected.logs("system-busybox"))["data"] == "absolute-fallback"

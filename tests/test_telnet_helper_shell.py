"""Real loopback Telnet execution with a minimal embedded login environment."""

import asyncio
import os
import shlex
import shutil
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
import telnetlib3

from remote_mng import transports
from remote_mng.errors import RemoteError


@pytest_asyncio.fixture
async def embedded_telnet(request):
    if os.name != "posix":
        pytest.skip("Real Linux/WSL login shell required")
    tasks = set()
    writers = set()
    with tempfile.TemporaryDirectory(prefix="rmg-telnet-shell-") as folder:
        root = Path(folder)
        empty_path = root / "empty-bin"
        empty_path.mkdir()
        if getattr(request, "param", None) == "busybox":
            binary = os.environ.get("RMG_TEST_BUSYBOX") or shutil.which("busybox")
            if not binary or not Path(binary).is_file():
                pytest.skip("Set RMG_TEST_BUSYBOX to a real BusyBox binary")
            (empty_path / "busybox").symlink_to(binary)

        async def shell(reader, writer):
            task = asyncio.current_task()
            tasks.add(task)
            writers.add(writer)
            child = await asyncio.create_subprocess_exec(
                "/bin/sh", stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                env={**os.environ, "PATH": str(empty_path), "HOME": str(root)},
            )

            async def read_output():
                while data := await child.stdout.read(4096):
                    writer.write(data.decode().replace("\n", "\r\n"))
                    await writer.drain()

            output = asyncio.create_task(read_output())
            try:
                while line := await reader.readline():
                    # Echo the sent wrapper, as a real terminal would. Neither
                    # execution marker may be accepted from this echo.
                    writer.write(line)
                    await writer.drain()
                    child.stdin.write(line.replace("\r\n", "\n").encode())
                    await child.stdin.drain()
            finally:
                try:
                    child.stdin.close()
                    await asyncio.wait_for(child.wait(), 3)
                    await output
                finally:
                    if child.returncode is None:
                        child.kill()
                        await child.wait()
                    output.cancel()
                    await asyncio.gather(output, return_exceptions=True)
                    writer.close()
                    writers.discard(writer)
                    tasks.discard(task)

        server = await telnetlib3.create_server(
            "127.0.0.1", 0, shell=shell, encoding="utf-8", connect_maxwait=0.1,
        )
        target = {"protocol": "telnet", "host": "127.0.0.1",
                  "port": server.sockets[0].getsockname()[1], "shell": "posix"}
        try:
            yield target, root
        finally:
            server.close()
            await server.wait_closed()
            for writer in list(writers):
                writer.close()
            if tasks:
                await asyncio.wait_for(asyncio.gather(*list(tasks), return_exceptions=True), 5)


async def test_telnet_missing_path_sh_uses_existing_absolute_shell(embedded_telnet):
    target, _ = embedded_telnet
    result = await transports.run_command(target, "printf 'embedded-ready'; exit 19", timeout=3)
    assert result["stdout"] == "embedded-ready"
    assert result["exit_code"] == 19


async def test_telnet_fallback_preserves_stdin_and_actual_exit(embedded_telnet):
    target, _ = embedded_telnet
    result = await transports.run_command(
        target, 'IFS= read -r line; printf "%s" "$line"; exit 23',
        input="quoted ' value\n", timeout=3,
    )
    assert result["stdout"] == "quoted ' value"
    assert result["exit_code"] == 23


async def test_telnet_fallback_never_replays_command_returning_127(embedded_telnet):
    target, root = embedded_telnet
    count = root / "executions"
    command = f"printf x >> {shlex.quote(str(count))}; exit 127"
    assert (await transports.run_command(target, command, timeout=3))["exit_code"] == 127
    assert count.read_text() == "x"


async def test_unknown_shell_never_opens_or_sends_bootstrap(monkeypatch):
    terminal = AsyncMock()
    monkeypatch.setattr(transports, "open_terminal", terminal)
    with pytest.raises(RemoteError) as error:
        await transports.run_command({"protocol": "telnet", "shell": "unknown"}, "printf unsafe")
    assert error.value.code == "unsupported"
    terminal.assert_not_called()


@pytest.mark.parametrize("embedded_telnet", ["busybox"], indirect=True)
async def test_telnet_uses_verified_busybox_shell_applet(embedded_telnet, monkeypatch):
    target, _ = embedded_telnet
    # Model a firmware without the usual absolute shell entrypoints. The
    # existing login shell is already running; only its child-shell choice is
    # unavailable. The chosen BusyBox is a real binary on the isolated PATH.
    monkeypatch.setattr(transports, "_POSIX_SHELL_CANDIDATES", ("/no/rmg-test-sh",))
    monkeypatch.setattr(transports, "_BUSYBOX_SHELL_CANDIDATES", ())
    result = await transports.run_command(target, "printf 'busybox-selected'; exit 17", timeout=3)
    assert result["stdout"] == "busybox-selected"
    assert result["exit_code"] == 17


async def test_telnet_does_not_mistake_ash_for_sh_applet(embedded_telnet, monkeypatch):
    target, root = embedded_telnet
    busybox = root / "trimmed-busybox"
    invoked = root / "wrong-applet-invoked"
    busybox.write_text(
        '#!/bin/sh\nif [ "$1" = --list ]; then printf "ash\\nsha256sum\\n"; exit 0; fi\n'
        f"printf x > {shlex.quote(str(invoked))}\nexit 0\n"
    )
    busybox.chmod(0o700)
    monkeypatch.setattr(transports, "_POSIX_SHELL_CANDIDATES", ("/no/rmg-test-sh",))
    monkeypatch.setattr(transports, "_BUSYBOX_SHELL_CANDIDATES", (str(busybox),))
    result = await transports.run_command(target, "printf 'must-not-run'", timeout=3)
    assert result["exit_code"] == 127
    assert "command was not executed" in result["stdout"]
    assert "must-not-run" not in result["stdout"]
    assert not invoked.exists()


@pytest.mark.parametrize("embedded_telnet", ["busybox"], indirect=True)
async def test_telnet_busybox_only_helper_install_and_durable_job(embedded_telnet):
    from remote_mng.jobs import JobClient

    target, root = embedded_telnet
    client = JobClient({**target, "helper_dir": str(root / "helper 'quoted'")})
    assert (await client.install())["verified"]
    assert (await client.health())["space_ready"]
    submitted = await client.start("printf first; /bin/sleep 0.2; printf second; exit 7", job_id="telnet-minimal")
    assert submitted["job_id"] == "telnet-minimal"
    # Every request makes a fresh Telnet connection. Querying via a new client
    # proves the helper job outlives the installation/submission connection.
    client = JobClient(client.target)
    for _ in range(40):
        status = await client.status("telnet-minimal")
        if status["state"] in {"succeeded", "failed"}:
            break
        await asyncio.sleep(0.05)
    else:
        raise AssertionError(f"Telnet helper job did not finish: {status}")
    assert status["state"] == "failed"
    assert status["exit_code"] == 7
    assert (await client.logs("telnet-minimal"))["data"] == "firstsecond"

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
from remote_mng.config import Target
from remote_mng.errors import RemoteError


@pytest_asyncio.fixture
async def embedded_telnet(request):
    if os.name != "posix":
        pytest.skip("Real Linux/WSL login shell required")
    tasks = set()
    writers = set()
    with tempfile.TemporaryDirectory(prefix="rmg-telnet-shell-") as folder:
        root = Path(folder)
        settings = getattr(request, "param", None)
        settings = settings if isinstance(settings, dict) else {"runtime": settings}
        empty_path = root / "empty-bin"
        empty_path.mkdir()
        if settings.get("runtime") == "busybox":
            binary = os.environ.get("RMG_TEST_BUSYBOX") or shutil.which("busybox")
            if not binary or not Path(binary).is_file():
                pytest.skip("Set RMG_TEST_BUSYBOX to a real BusyBox binary")
            (empty_path / "busybox").symlink_to(binary)

        async def shell(reader, writer):
            task = asyncio.current_task()
            tasks.add(task)
            writers.add(writer)
            with (root / "connection-count").open("a") as count:
                count.write("1\n")
            child = await asyncio.create_subprocess_exec(
                "/bin/sh", stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                env={**os.environ, "PATH": "/usr/bin:/bin" if settings.get("runtime") == "native" else str(empty_path),
                     "HOME": str(root)},
            )

            async def read_output():
                while data := await child.stdout.read(4096):
                    text = data.decode().replace("\n", "\r\n")
                    width = 7 if settings.get("fragment") else len(text)
                    for start in range(0, len(text), width):
                        writer.write(text[start:start + width])
                        await writer.drain()
                        if settings.get("fragment"):
                            await asyncio.sleep(.001)

            output = asyncio.create_task(read_output())
            try:
                if settings.get("login"):
                    writer.write("Username: ")
                    await writer.drain()
                    assert (await reader.readline()).strip() == "root"
                    writer.write("Password: ")
                    await writer.drain()
                    assert (await reader.readline()).strip() == "synthetic-test-only"
                # Firmware can enter a root shell directly without a username
                # or password exchange. The prompt only establishes readiness;
                # the automatic mode still has to prove Shell execution.
                writer.write("READY_FOR_INPUT" if settings.get("login") else "openUBMC simulator\r\nroot@bmc:~# ")
                await writer.drain()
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
        if settings.get("login") == "steps":
            target["login_steps"] = [
                {"expect": "Username: ", "send": "root", "timeout": 1},
                {"expect": "Password: ", "send": "synthetic-test-only", "timeout": 1},
                {"expect": "READY_FOR_INPUT", "timeout": 1},
            ]
        elif settings.get("login") == "flow":
            target["login_flow"] = {"start": "username", "timeout": 3, "steps": [
                {"id": "username", "expect": "Username: ", "send": "root", "next": "password"},
                {"id": "password", "expect": "Password: ", "send": "synthetic-test-only", "next": "ready"},
                {"id": "ready", "expect": "READY_FOR_INPUT", "finish": True},
            ]}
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


async def test_auto_probe_and_command_share_one_connection_without_replay(embedded_telnet):
    target, root = embedded_telnet
    target["shell"] = "auto"
    count = root / "business-count"
    command = f'IFS= read -r line; printf "%s" "$line"; printf x >> {shlex.quote(str(count))}; exit 127'
    result = await transports.run_command(target, command, input="quoted ' stdin\n", timeout=3)
    assert result["exit_code"] == 127
    assert result["stdout"] == "quoted ' stdin"
    assert count.read_text() == "x"
    assert (root / "connection-count").read_text() == "1\n"


@pytest.mark.parametrize("embedded_telnet", [
    {"runtime": "native", "login": "steps"},
    {"runtime": "native", "login": "flow"},
    {"runtime": "native", "fragment": True},
], indirect=True)
async def test_auto_after_login_final_observation_and_fragmented_nonce(embedded_telnet):
    target, root = embedded_telnet
    target["shell"] = "auto"
    result = await transports.run_command(target, "printf 'confirmed-after-login'; exit 9", timeout=3)
    assert result["stdout"] == "confirmed-after-login"
    assert result["exit_code"] == 9
    assert (root / "connection-count").read_text() == "1\n"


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


@pytest.mark.parametrize("embedded_telnet", ["native", "busybox"], indirect=True)
async def test_default_telnet_detects_direct_shell_and_installs_helper(embedded_telnet):
    """A new Telnet device must not need an obscure shell='posix' override."""
    from remote_mng.jobs import JobClient

    target, root = embedded_telnet
    target.pop("shell")
    target = Target(**target, helper_dir=str(root / "auto helper 'quoted'")).model_dump(exclude_none=True)
    client = JobClient(target)
    assert (await client.install())["verified"]
    assert (await client.health())["space_ready"]
    submitted = await client.start(
        "printf 'auto-first'; /bin/sleep 0.2; printf 'auto-second'; exit 7",
        job_id="telnet-auto-default",
    )
    assert submitted["job_id"] == "telnet-auto-default"
    # Each operation, including these new-client queries, reconnects to Telnet.
    # The remote job and its log must survive the submitting connection.
    client = JobClient(target)
    for _ in range(40):
        status = await client.status("telnet-auto-default")
        if status["state"] in {"succeeded", "failed"}:
            break
        await asyncio.sleep(0.05)
    else:
        raise AssertionError(f"Automatic Telnet job did not finish: {status}")
    assert status["state"] == "failed"
    assert status["exit_code"] == 7
    assert (await client.logs("telnet-auto-default"))["data"] == "auto-firstauto-second"

"""Automatic Telnet detection must prove execution before sending real work."""

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
import telnetlib3

from remote_mng import transports
from remote_mng.config import Target
from remote_mng.errors import RemoteError
from remote_mng.jobs import JobClient


@asynccontextmanager
async def untrusted_telnet(*, chunks, reply="echo"):
    """Actual loopback Telnet with deliberately untrusted, recorded input."""
    received, writers, tasks = [], set(), set()

    async def shell(reader, writer):
        task = asyncio.current_task()
        tasks.add(task)
        writers.add(writer)
        try:
            for delay, text in chunks:
                await asyncio.sleep(delay)
                writer.write(text)
                await writer.drain()
            while line := await reader.readline():
                received.append(line)
                if reply == "echo":
                    writer.write(line)
                elif reply == "restricted":
                    writer.write("Invalid command: use ipmcget or ipmcset\r\nBMC# ")
                elif reply == "password_again":
                    writer.write("Login incorrect\r\nPassword: ")
                await writer.drain()
        except (ConnectionError, BrokenPipeError):
            pass
        finally:
            writer.close()
            writers.discard(writer)
            tasks.discard(task)

    server = await telnetlib3.create_server(
        "127.0.0.1", 0, shell=shell, encoding="utf-8", connect_maxwait=0.05,
    )
    target = {"protocol": "telnet", "shell": "auto", "host": "127.0.0.1",
              "port": server.sockets[0].getsockname()[1]}
    try:
        yield target, received
    finally:
        server.close()
        await server.wait_closed()
        for writer in list(writers):
            writer.close()
        if tasks:
            await asyncio.wait_for(asyncio.gather(*list(tasks), return_exceptions=True), 3)


def test_new_direct_telnet_defaults_to_auto_but_explicit_unknown_is_preserved():
    assert Target(protocol="telnet", host="127.0.0.1").shell == "auto"
    assert Target(protocol="telnet", host="127.0.0.1", shell="unknown").shell == "unknown"
    assert Target(protocol="ssh", host="127.0.0.1").shell == "posix"
    assert Target(protocol="telnet", host="127.0.0.1",
                  login_steps=[{"expect": "login:", "send": "root"}]).shell == "unknown"


@pytest.mark.parametrize("reply", ["echo", "restricted"])
async def test_prompt_or_echo_never_proves_shell_and_never_sends_business_command(reply):
    async with untrusted_telnet(chunks=[(0, "BMC# ")], reply=reply) as (target, received):
        with pytest.raises(RemoteError) as error:
            await transports.run_command(target, "printf BUSINESS_MUST_NOT_RUN", timeout=0.8)
        assert error.value.code == "shell_not_confirmed"
        assert received, "The ready prompt should permit a bounded read-only probe"
        assert "BUSINESS_MUST_NOT_RUN" not in "".join(received)
        assert len(received) == 1, "A failed probe must not retry or send Shell wrappers"
        assert len(received[0]) < 512


@pytest.mark.parametrize("chunks", [
    [(0, "Login: ")],
    [(0, "Username: ")],
    [(0.2, "Password: ")],
    [(0, "Welcome\r\nPass"), (0.2, "word: ")],
    [(0, "openUBMC\r\nUser"), (0.2, "name: ")],
])
async def test_authentication_prompt_sends_no_probe_or_business_input(chunks):
    async with untrusted_telnet(chunks=chunks) as (target, received):
        with pytest.raises(RemoteError) as error:
            await transports.run_command(target, "printf BUSINESS_MUST_NOT_RUN", timeout=1)
        assert error.value.code == "login_required"
        assert received == []


async def test_silent_entry_sends_no_probe_or_business_input():
    async with untrusted_telnet(chunks=[]) as (target, received):
        with pytest.raises(RemoteError) as error:
            await transports.run_command(target, "printf BUSINESS_MUST_NOT_RUN", timeout=0.5)
        assert error.value.code == "shell_not_confirmed"
        assert received == []


async def test_login_steps_ending_in_password_send_must_observe_new_prompt(monkeypatch):
    monkeypatch.setenv("RMG_SYNTHETIC_TELNET_PASSWORD", "synthetic-test-only")
    async with untrusted_telnet(chunks=[(0, "Password: ")], reply="password_again") as (target, received):
        target["login_steps"] = [{"expect": "Password: ", "send_env": "RMG_SYNTHETIC_TELNET_PASSWORD", "timeout": 1}]
        with pytest.raises(RemoteError) as error:
            await transports.run_command(target, "printf BUSINESS_MUST_NOT_RUN", timeout=1)
        assert error.value.code == "login_required"
        assert received == ["synthetic-test-only\r\n"], "Only the configured credential may be sent; no Shell probe"


@pytest.mark.parametrize("operation", ["install", "health", "environment"])
async def test_explicit_unknown_helper_remains_zero_connection_and_zero_input(monkeypatch, operation):
    open_terminal = AsyncMock()
    monkeypatch.setattr(transports, "open_terminal", open_terminal)
    client = JobClient({"protocol": "telnet", "shell": "unknown", "host": "127.0.0.1"})
    with pytest.raises(RemoteError) as error:
        await getattr(client, operation)()
    assert error.value.code == "helper_shell_required"
    open_terminal.assert_not_called()

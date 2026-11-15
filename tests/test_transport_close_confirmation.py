"""Closing a Telnet writer must also release its actual socket."""
import asyncio
import os
import socket
import time

import pytest
import telnetlib3

from remote_mng import transports
from remote_mng.errors import RemoteError


@pytest.mark.parametrize(("confirm_abort", "abort_timeout", "writer_already_closed"), [
    pytest.param(True, .04, False, id="immediate-abort"),
    pytest.param(False, .04, False, id="retry"),
    # Abort releases the handle synchronously, with no time for another polling turn.
    pytest.param(False, 0, False, id="abort-at-deadline"),
    pytest.param(False, .04, True, id="writer-closed-before-cleanup"),
])
async def test_premature_writer_close_waits_for_socket_and_retains_abort_on_retry(
    monkeypatch, confirm_abort, abort_timeout, writer_already_closed
):
    monkeypatch.setattr(transports, "_CLOSE_TIMEOUT", .02)
    monkeypatch.setattr(transports, "_ABORT_TIMEOUT", abort_timeout)

    class Socket:
        descriptor = 17
        def fileno(self):
            return self.descriptor

    class Transport:
        confirmations = confirm_abort
        aborts = 0
        socket = Socket()
        def get_extra_info(self, name):
            assert name == "socket"
            return self.socket
        def abort(self):
            self.aborts += 1
            if self.confirmations:
                self.socket.descriptor = -1

    class Writer:
        transport = Transport()
        def close(self):
            # Match telnetlib3: it clears the transport and announces closure
            # while the transport can still be draining buffered bytes.
            self.transport = None
        async def wait_closed(self):
            await asyncio.sleep(0)

    writer = Writer()
    transport = writer.transport
    terminal = transports.Terminal(None, writer)
    if writer_already_closed:
        writer.close()
    if not confirm_abort:
        with pytest.raises(RemoteError) as error:
            await asyncio.wait_for(terminal.close(), 1)
        assert error.value.code == "connection_close_unconfirmed"
        assert transport.socket.fileno() == 17 and not terminal._closed
        assert transport.aborts == 1
        transport.confirmations = True
    result = await asyncio.wait_for(terminal.close(), 1)
    assert result == {"closed": True, "forced": True, "protocol": "telnet"}
    assert transport.socket.fileno() == -1 and terminal._closed
    assert transport.aborts == (1 if confirm_abort else 2)
    assert terminal._close_transport is None and terminal._close_socket is None
    assert await terminal.close() == result


async def test_late_event_loop_turn_confirms_graceful_close_without_abort(monkeypatch):
    monkeypatch.setattr(transports, "_CLOSE_TIMEOUT", .02)
    loop = asyncio.get_running_loop()
    with socket.socket() as sock:
        def release_after_stall():
            # The timeout and the next socket observation both become runnable.
            time.sleep(.08)
            sock.close()

        class Writer:
            def get_extra_info(self, name):
                assert name == "socket"
                return sock

            def close(self):
                pass

            async def wait_closed(self):
                loop.call_soon(release_after_stall)

            def abort(self):
                pytest.fail("An already released socket must count as graceful")

        writer = Writer()
        writer.transport = writer
        result = await transports.Terminal(None, writer).close()
        assert result == {"closed": True, "forced": False, "protocol": "telnet"}
        assert sock.fileno() == -1


async def test_closed_socket_still_requires_writer_confirmation(monkeypatch):
    monkeypatch.setattr(transports, "_CLOSE_TIMEOUT", .02)
    monkeypatch.setattr(transports, "_ABORT_TIMEOUT", .02)
    confirmed = asyncio.Event()

    with socket.socket() as sock:
        class Writer:
            def get_extra_info(self, name):
                assert name == "socket"
                return sock

            def close(self):
                sock.close()

            async def wait_closed(self):
                await confirmed.wait()

            def abort(self):
                assert sock.fileno() == -1

        writer = Writer()
        writer.transport = writer
        terminal = transports.Terminal(None, writer)
        with pytest.raises(RemoteError) as error:
            await terminal.close()
        assert error.value.code == "connection_close_unconfirmed" and not terminal._closed
        confirmed.set()
        assert await terminal.close() == {"closed": True, "forced": False, "protocol": "telnet"}


async def test_real_loopback_telnet_backpressure_cannot_leave_socket_open(monkeypatch):
    monkeypatch.setattr(transports, "_CLOSE_TIMEOUT", .05)
    monkeypatch.setattr(transports, "_ABORT_TIMEOUT", .5)
    peers = []

    class PausedPeer(asyncio.Protocol):
        def connection_made(self, transport):
            peers.append(transport)
            transport.pause_reading()

    server = await asyncio.get_running_loop().create_server(PausedPeer, "127.0.0.1", 0)
    transport = None
    try:
        reader, writer = await telnetlib3.open_connection(
            "127.0.0.1", server.sockets[0].getsockname()[1], encoding="utf-8",
            connect_minwait=.01, connect_maxwait=.05)
        transport = writer.transport
        sock = transport.get_extra_info("socket")
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 16384)
        # Multiple writes also populate the Windows proactor's pending buffer.
        for _ in range(8):
            writer.write("x" * (1024 * 1024))
        assert transport.get_write_buffer_size() > 0, "Fixture must create actual socket backpressure"
        terminal = transports.Terminal(reader, writer)
        first, second = await asyncio.wait_for(asyncio.gather(terminal.close(), terminal.close()), 3)
        assert first == second == await terminal.close()
        assert first["closed"] and first["protocol"] == "telnet"
        if os.name != "nt":  # The proactor may release the socket during graceful close.
            assert first["forced"]
        assert sock.fileno() == -1
        assert transport.get_write_buffer_size() == 0
    finally:
        if transport is not None:
            transport.abort()
        for peer in peers:
            peer.abort()
        server.close()
        await server.wait_closed()
        await asyncio.sleep(0)

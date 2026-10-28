"""Closing a Telnet writer must also release its actual socket."""
import asyncio
import os

import pytest
import telnetlib3

from remote_mng import transports
from remote_mng.errors import RemoteError


@pytest.mark.parametrize("confirm_abort", [True, False])
async def test_premature_writer_close_waits_for_socket_and_retains_abort_on_retry(monkeypatch, confirm_abort):
    monkeypatch.setattr(transports, "_CLOSE_TIMEOUT", .02)
    monkeypatch.setattr(transports, "_ABORT_TIMEOUT", .04)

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


@pytest.mark.skipif(os.name == "nt", reason="POSIX selector transport retains backpressured writes; synthetic case also runs on Windows")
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
        socket = transport.get_extra_info("socket")
        writer.write("x" * (16 * 1024 * 1024))
        assert transport.get_write_buffer_size() > 0, "Fixture must create actual socket backpressure"
        result = await asyncio.wait_for(transports.Terminal(reader, writer).close(), 2)
        assert result["closed"] and result["forced"]
        assert socket.fileno() == -1
        assert transport.get_write_buffer_size() == 0
    finally:
        if transport is not None:
            transport.abort()
        for peer in peers:
            peer.abort()
        server.close()
        await server.wait_closed()
        await asyncio.sleep(0)

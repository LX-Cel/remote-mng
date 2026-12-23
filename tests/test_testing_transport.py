"""Byte evidence uses actual SSH/Telnet framing, not a second reader."""
import asyncio

import pytest

from remote_mng.testing_simulator import CTPSimulator
from remote_mng.transports import Terminal, open_terminal


async def until(terminal, text):
    output = ""
    async with asyncio.timeout(5):
        while text not in output:
            chunk = await terminal.read()
            assert chunk, output
            output += chunk
    return output


@pytest.mark.parametrize("target", ["sim-ssh", "sim-telnet"])
async def test_binary_application_stream_over_real_transports(tmp_path, target):
    sim = await CTPSimulator(tmp_path / "server").start()
    terminal = None
    try:
        terminal = await open_terminal(sim.document()["targets"][target], capture_bytes=True)
        capture = []
        terminal.set_capture(lambda data, metadata: capture.append((data, metadata)))
        await terminal.write("ctp\n")
        await until(terminal, "CTP> ")
        await terminal.write("TI RUN byte-proof 0.05 async pass\n")
        output = await until(terminal, "RESULT byte-proof PASS")
        raw = b"".join(data for data, _ in capture)
        assert "中文 🧪" in output
        assert "中文 🧪".encode() in raw
        assert b"\x1b[?2004h" in raw
        assert all(meta["byte_exact_except_redactions"] for _, meta in capture)
        assert sim.starts == ["byte-proof"]
    finally:
        if terminal:
            await terminal.close()
        await sim.close()


@pytest.mark.parametrize("encoding", ["utf-8", "gb18030"])
async def test_text_telnet_without_binary_negotiation_preserves_configured_charset(encoding):
    """Many embedded consoles start writing immediately, without negotiating BINARY."""
    received = asyncio.get_running_loop().create_future()
    banner = "板端已就绪\r\n".encode(encoding)
    reply = "查看版本\r\n".encode(encoding)

    async def peer(reader, writer):
        try:
            writer.write(banner[:1])
            await writer.drain()
            await asyncio.sleep(.02)
            writer.write(banner[1:])
            await writer.drain()
            data = await reader.readline()
            received.set_result(data)
        finally:
            writer.close()
            await writer.wait_closed()

    async with await asyncio.start_server(peer, "127.0.0.1", 0) as listener:
        config = {"protocol": "telnet", "host": "127.0.0.1", "port": listener.sockets[0].getsockname()[1],
                  "encoding": encoding}
        terminal = await open_terminal(config)
        try:
            output = await until(terminal, "\n")
            await terminal.write("查看版本\r\n")
            assert output == banner.decode(encoding)
            assert await asyncio.wait_for(received, 3) == reply
        finally:
            await terminal.close()


class ByteReader:
    def __init__(self, chunks):
        self.chunks = iter(chunks)

    async def read(self, n):
        return next(self.chunks, b"")


class ByteWriter:
    def __init__(self):
        self.data = bytearray()

    def write(self, data):
        self.data.extend(data)

    async def drain(self):
        pass

    def close(self):
        pass


async def test_capture_preserves_invalid_bytes_and_masks_split_secret():
    terminal = Terminal(ByteReader([b"good\xff secre", b"t-value done\xe4\xb8", b"\xad", b""]),
                        ByteWriter(), byte_encoding="utf-8")
    terminal._secrets.append("secret-value")
    capture = []
    terminal.set_capture(lambda data, metadata: capture.append(data))
    text = ""
    while chunk := await terminal.read():
        text += chunk
    assert text == "good� [REDACTED] done中"
    assert b"".join(capture) == b"good\xff [REDACTED] done\xe4\xb8\xad"
    await terminal.write("中文\n")
    assert terminal.writer.data == "中文\n".encode()
    await terminal.close()


async def test_partial_secret_is_masked_when_connection_closes():
    terminal = Terminal(ByteReader([b"visible sec"]), ByteWriter(), byte_encoding="utf-8")
    terminal._secrets.append("secret-value")
    captured = []
    terminal.set_capture(lambda data, metadata: captured.append(data))
    assert await terminal.read() == "visible "
    await terminal.close()
    assert b"".join(captured) == b"visible [REDACTED]"


async def test_simulator_never_overwrites_existing_directory(tmp_path):
    from remote_mng.errors import RemoteError
    from remote_mng.testing_simulator import run
    marker = tmp_path / "keep.txt"
    marker.write_text("unchanged")
    with pytest.raises(RemoteError, match="new directory"):
        await run(tmp_path)
    assert marker.read_text() == "unchanged"

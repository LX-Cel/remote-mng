"""A real loopback PTY for browser keystrokes and Agent handoff acceptance."""
import asyncio
import re
from contextlib import asynccontextmanager

import asyncssh

from remote_mng.session_shell import enable_command, frame_command


class SharedShell(asyncssh.SSHServerSession):
    def __init__(self, received, echo_gate=None, *, prompt="fixture> "):
        self.received = received
        self.prompt = prompt
        self.channel = None
        self.typed = ""
        self.checks = 0
        self.echo = True
        self.echo_gate = echo_gate
        self.deferred_reply = None

    def connection_made(self, channel):
        self.channel = channel

    def pty_requested(self, term_type, term_size, term_modes):
        return True

    def shell_requested(self):
        return True

    def session_started(self):
        self.channel.write("\x1b[32mREADY\x1b[0m\r\nfixture> ")

    def terminal_size_changed(self, width, height, pixwidth, pixheight):
        # Leave the live echo intact while the browser exercises line reflow.
        if self.typed.startswith("zoom-"):
            return
        self.channel.write(f"\r\nTTY-SIZE {width}x{height}\r\n")

    def finish_frame(self, prefix, output):
        self.channel.write(f"{output}\r\n{prefix}END:0:hi:0:1\x1f{self.prompt}")

    async def quiet_reply(self, prefix):
        while not self.echo_gate.exists():
            await asyncio.sleep(.02)
        self.finish_frame(prefix, "QUIET EXEC COMPLETE")

    def receive_frame(self, line):
        marker = re.search(r"'RMG:([a-f0-9]{32}):'", line)
        if not marker:
            return False
        nonce = marker[1]
        prefix = f"\x1eRMG:{nonce}:"
        echoed_line_end = "\r\n" if self.echo else ""
        if line == enable_command(nonce):
            self.channel.write(f"{echoed_line_end}{prefix}READY:hi:0:1\x1ffixture> ")
            return True
        if line == frame_command("ctp-check --version", nonce):
            self.checks += 1
            self.channel.write(f"{echoed_line_end}{prefix}BEGIN\x1f")
            self.finish_frame(prefix, "\r\n".join((
                "\x1b[36m设备信息\x1b[0m    CTP 验证板 A",
                f"运行版本    build-42.{self.checks}", "加载结果    \x1b[32m完成\x1b[0m",
                "TI 日志     /tmp/board/ti.log", "启动自检    8 / 8", "通信检查    连接正常",
                "WARNING     温度传感器等待校准", "启动耗时    2.7 s")))
            return True
        if line == frame_command("ti-check", nonce):
            self.channel.write(f"{echoed_line_end}{prefix}BEGIN\x1f")
            self.channel.write(f"\x1b[31mERROR\x1b[0m  回读版本不匹配\r\n{prefix}END:1:hi:0:1\x1f{self.prompt}")
            return True
        for original, output in (("check-first", "FIRST RECEIPT"), ("check-second", "SECOND RECEIPT"),
                                 ("native-framed", "FRAMED REAL OUTPUT"), ("agent-no-echo", None),
                                 ("synthetic-sensitive-input", "QUIET RESULT")):
            if line != frame_command(original, nonce):
                continue
            self.channel.write(f"{echoed_line_end}{prefix}BEGIN\x1f")
            if output is None:
                self.deferred_reply = asyncio.create_task(self.quiet_reply(prefix))
            else:
                self.finish_frame(prefix, output)
            return True
        return False

    def connection_lost(self, exc):
        if self.deferred_reply is not None:
            self.deferred_reply.cancel()

    def data_received(self, data, datatype):
        self.received.append(data)
        if "\x1b[A" in data or "\x1bOA" in data:
            self.channel.write("\r\nHISTORY-KEY\r\n")
        if "\t" in data:
            self.channel.write("\r\nTAB-KEY\r\n")
        if "\x03" in data:
            self.channel.write("\r\nINTERRUPTED\r\n")
        for character in data:
            if character in ("\r", "\n"):
                command = self.typed
                self.typed = ""
                if self.receive_frame(command):
                    continue
                if command == "screen":
                    # Fill the negotiated 80x24 screen through the last cell.
                    # Visible edges catch clipping and unused bands at odd zoom.
                    rows = "".join(
                        f"\x1b[{row};1H| {row:02d}  中文终端   CPU: 5%   MEM: 18%\x1b[{row};80H|"
                        for row in range(2, 25)
                    )
                    self.channel.write("\x1b[?1049h\x1b[H\x1b[2JFULL-SCREEN" + rows)
                elif command == "quit-screen":
                    self.channel.write("\x1b[?1049l\r\nNORMAL-SCREEN\r\nfixture> ")
                elif command == "scroll-fill":
                    history = "".join(f"SCROLL-HISTORY-{index:02d}\r\n" for index in range(70))
                    self.channel.write("\r\n" + history + "SCROLL-HISTORY-END\r\nfixture> ")
                elif command == "scroll-native":
                    # Cursor addressing requires a fixed grid without discarding scrollback.
                    history = "".join(f"NATIVE-ROW-{index:03d}\r\n" for index in range(200))
                    self.channel.write("\x1b[5;7H\r\n" + history + "NATIVE-END\r\nfixture> ")
                elif command == "log-fixture":
                    history = "".join(f"TRACE-{index:05d}  回读模块 {index % 16:02d}  正常\r\n" for index in range(12000))
                    self.channel.write("\r\n" + history + "TRACE-DONE\r\nfixture> ")
                elif command == "scroll-more":
                    self.channel.write("\r\n\x1b[32mSCROLL-GREEN\x1b[0m\r\nSCROLL-PLAIN\r\nfixture> ")
                elif command == "disable-echo":
                    self.echo = False
                    self.channel.write("\r\nECHO DISABLED\r\nfixture> ")
                elif command and not self.echo:
                    self.channel.write("\r\nQUIET RESULT\r\nfixture> ")
                elif command:
                    self.channel.write(f"\r\nRESULT {command}\r\nfixture> ")
            elif character != "\x03" and character >= " ":
                self.typed += character
                if self.echo:
                    self.channel.write(character)
        if "\t" in data or "\x03" in data or "\x1b" in data:
            self.typed = ""

    def eof_received(self):
        self.channel.exit(0)
        return False


@asynccontextmanager
async def shared_terminal(client, root, executable, *, collaboration=False, workspace=False):
    received = []
    telnet_input = bytearray()
    telnet_peers = set()
    echo_gate = root / "allow-quiet-output"

    class Server(asyncssh.SSHServer):
        def begin_auth(self, username):
            return False

        def session_requested(self):
            return SharedShell(received, echo_gate, prompt="fixture@board:~$ " if collaboration or workspace else "fixture> ")

    async def telnet_shell(reader, writer):
        telnet_peers.add(writer)
        try:
            writer.write(b"TELNET-READY\r\n")
            await writer.drain()
            while data := await reader.read(4096):
                telnet_input.extend(data)
                if b"human-telnet\r" in telnet_input:
                    writer.write(b"\r\nRESULT human-telnet\r\n")
                    await writer.drain()
                    break
        finally:
            writer.close()
            await writer.wait_closed()
            telnet_peers.discard(writer)

    key = asyncssh.generate_private_key("ssh-ed25519")
    async with asyncssh.create_server(Server, "127.0.0.1", 0, server_host_keys=[key], line_editor=False) as server:
        port = server.get_port()
        known = root / "shared-terminal-known-hosts"
        known.write_text(f"[127.0.0.1]:{port} {key.export_public_key().decode()}", encoding="ascii")
        await client.call("target.put", {"name": "shared-pty", "config": {
            "host": "127.0.0.1", "port": port, "known_hosts": str(known), "ssh_config": [],
            "client_keys": [], "username": "fixture"}})
        telnet = await asyncio.start_server(telnet_shell, "127.0.0.1", 0)
        await client.call("target.put", {"name": "shared-telnet", "config": {
            "protocol": "telnet", "host": "127.0.0.1", "port": telnet.sockets[0].getsockname()[1], "shell": "unknown"}})
        def verify():
            wire = "".join(received)
            if workspace:
                assert wire.count("ctp-check --version") == 2
                assert wire.count("ti-check") == 1
                assert wire.count("check-first") == 1 and wire.count("check-second") == 1
                assert "should-stay-local" not in wire and "example-not-a-real-secret" not in wire
                assert wire.count("native-framed") == 1, "Lost acknowledgements must never replay a command"
                assert wire.count("log-fixture") == 1 and "blocked-input" not in wire
                assert "must-not-send" not in wire and "private-value" not in wire
                assert not telnet_input, "Observing a split must not write to that session"
                return
            if collaboration:
                assert wire.count("中文first-input\r") == 1
                assert "aborted-tail" not in wire and "\x03" not in wire
                assert wire.count("partial-line\r") == 1
                assert "blocked-input" not in wire
                assert wire.count("native-framed") == 1
                assert not telnet_input
                return
            assert wire.count("human-中文") == 1
            assert wire.count("human-paste") == 1
            assert wire.count("zoom-") == 1 and wire.count("尾-ok\r") == 1
            assert wire.count("human-receipt") == 1
            assert wire.count("native-framed") == 1
            assert wire.count("agent-before") == 1
            assert wire.count("agent-after") == 1
            assert wire.count("agent-no-echo") == 1
            assert wire.count("synthetic-sensitive-input") == 1
            assert "\t" in wire and ("\x1b[A" in wire or "\x1bOA" in wire) and "\x03" in wire
            assert telnet_input.count(b"human-telnet\r") == 1

        try:
            yield {"RMG_SMOKE_CLI": str(executable), "RMG_SMOKE_ECHO_GATE": str(echo_gate)}, verify
        finally:
            telnet.close()
            for writer in tuple(telnet_peers):
                writer.close()
            await telnet.wait_closed()

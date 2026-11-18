"""Network boundaries for remote execution, terminals, and file transfer.

No connection disables SSH host-key checking. Interactive terminals never infer
command success from a prompt, and a lost execution channel means unknown outcome.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import hashlib
import logging
import os
import posixpath
import re
import shlex
import socket
import stat
import threading
import time
import uuid
import weakref
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Callable

import asyncssh
import telnetlib3
import regex

from .errors import RemoteError
from .connection_routes import diagnostic, enrich, proxy_socket


COMMAND_OUTPUT_LIMIT = 16 * 1024 * 1024
_CLOSE_TIMEOUT = 3
_ABORT_TIMEOUT = 1
# Coordinate final publication by this manager. A third-party writer on the
# device is outside the lock, so re-read the selected file immediately before rename.
_REMOTE_PUBLICATIONS = weakref.WeakValueDictionary()
_LOCAL_PUBLICATIONS = tuple(threading.Lock() for _ in range(64))


class ConnectionTarget(dict):
    """A resolved target and its manager's observation callback.

    The callback belongs to this snapshot, not to the event loop or task.
    Config hashes, job fingerprints and wire data use only the dictionary fields.
    A derived jump/transfer config therefore never inherits a terminal observer.
    """

    def __init__(self, config, on_connected):
        super().__init__(config)
        self.on_connected = on_connected


def report_connected(target, channel):
    if isinstance(target, ConnectionTarget):
        try:
            target.on_connected(channel)
        except Exception as exc:
            # Losing local monitoring evidence must not fail or replay user work.
            logging.getLogger(__name__).warning("Could not record connection observation (%s)", type(exc).__name__)


class _DiagnosticSSH:
    """One inspection owns its transport; each probe still owns its channel."""

    def __init__(self, target):
        self.target = target
        self.task = asyncio.current_task()
        self.connection = None

    def accepts(self, target, file_channel):
        if self.target.get("protocol", "ssh") != "ssh":
            return False
        if not file_channel:
            return self.target == target
        if any(cfg.get("login_steps") or cfg.get("login_flow") for cfg in (self.target, target)):
            # A menu can switch machines or accounts after SSH authenticates.
            return False
        # Fail closed on future connection settings. _transfer_target drops
        # empty login rules on explicit overrides and normalizes the protocol.
        def endpoint(config):
            return {**{k: v for k, v in config.items() if k not in ("login_steps", "login_flow")},
                    "protocol": config.get("protocol", "ssh")}
        return endpoint(self.target) == endpoint(target)


_diagnostic = ContextVar("_diagnostic", default=None)


def in_diagnostic_scope():
    scope = _diagnostic.get()
    # ContextVars propagate to child tasks, which must own their own transports.
    return scope is not None and scope.task is asyncio.current_task()


@contextlib.asynccontextmanager
async def diagnostic_ssh(target):
    scope = _DiagnosticSSH(target)
    token = _diagnostic.set(scope)
    try:
        yield
    finally:
        _diagnostic.reset(token)
        if scope.connection is not None:
            await _close_ssh(scope.connection)


async def _acquire_ssh(target, *, file_channel=False):
    scope = _diagnostic.get()
    shared = in_diagnostic_scope() and scope.accepts(target, file_channel)
    if shared and scope.connection is not None:
        # Even a dropped connection remains bound to this inspection. A failed
        # channel must not reconnect and replay a command under new credentials.
        return scope.connection, True
    conn = await connect_ssh(target)
    if shared:
        scope.connection = conn
    if not file_channel and not (target.get("login_steps") or target.get("login_flow")):
        report_connected(target, "terminal")
    return conn, shared


@contextlib.asynccontextmanager
async def ssh_connection(target, *, file_channel=False):
    conn, borrowed = await _acquire_ssh(target, file_channel=file_channel)
    try:
        yield conn
    finally:
        if not borrowed:
            await _close_ssh(conn)


def _output_limit() -> RemoteError:
    return RemoteError(
        "output_limit", "Command output exceeded 16 MiB; use a durable job and read logs incrementally",
        {"outcome": "unknown", "limit_bytes": COMMAND_OUTPUT_LIMIT},
    )


def _secret(target: dict[str, Any], name: str) -> str | None:
    from .credentials import resolve
    return resolve(target, name)


def _error(exc: Exception, operation: str, *, unknown: bool = False, stage=None, route="target", trace=None) -> RemoteError:
    stage = stage or ("command" if operation == "Command" else "file_transfer" if operation == "File transfer" else "terminal")
    if isinstance(exc, asyncssh.HostKeyNotVerifiable):
        stage = "host_key"
    elif isinstance(exc, asyncssh.PermissionDenied):
        stage = "authentication"
    elif isinstance(exc, socket.gaierror):
        stage = "dns"
    actions = ["query_original_resource"] if unknown else {
        "host_key": ["verify_host_key_out_of_band", "update_verified_known_hosts"],
        "authentication": ["inspect_credential_reference", "do_not_retry_same_credentials"],
        "dns": ["inspect_target_address"], "tcp": ["inspect_network_route"],
        "sftp": ["inspect_transfer_endpoint", "configure_separate_transfer_endpoint"],
    }.get(stage, ["inspect_configuration"])
    details = {"diagnostic": diagnostic(stage, route=route, business_input="unknown" if unknown else "not_sent", actions=actions, trace=trace)}
    details.update(error_type=type(exc).__name__, errno=getattr(exc, "errno", None))
    if unknown:
        details["outcome"] = "unknown"
    if isinstance(exc, (TimeoutError, asyncssh.TimeoutError)):
        return RemoteError("timeout", f"{operation} timed out", details)
    if isinstance(exc, asyncssh.HostKeyNotVerifiable):
        return RemoteError("host_key_untrusted", "SSH host key is unknown or changed; verify known_hosts", details)
    if isinstance(exc, asyncssh.PermissionDenied):
        return RemoteError("authentication_failed", "SSH authentication failed", details)
    if isinstance(exc, socket.gaierror):
        return RemoteError("dns_failed", "Target name resolution failed", details)
    if isinstance(exc, ConnectionRefusedError):
        return RemoteError("connection_refused", "TCP connection was refused", details)
    # Do not expose raw library messages: they may contain credentials or commands.
    return RemoteError("transport_error", f"{operation} failed ({type(exc).__name__})", details)


async def _await_connection_closed(wait_closed, abort, protocol, *, sock=None):
    """Bound graceful close and explicitly confirm the forced-close fallback."""
    waiter = asyncio.create_task(wait_closed())
    loop = asyncio.get_running_loop()

    async def confirm(timeout):
        deadline = loop.time() + timeout
        if not waiter.done():
            done, _ = await asyncio.wait((waiter,), timeout=timeout)
            if not done:
                raise TimeoutError
        waiter.result()
        # Observe the handle in the closing task. If the loop wakes up late,
        # its last observation must still distinguish a closed socket from an open one.
        while sock is not None and sock.fileno() >= 0:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise TimeoutError
            await asyncio.sleep(min(.01, remaining))

    forced = False
    try:
        try:
            await confirm(_CLOSE_TIMEOUT)
        except asyncio.CancelledError:
            if abort:
                abort()
            raise
        except Exception:
            if not abort:
                raise RemoteError("connection_close_unconfirmed", "Local connection close could not be confirmed",
                                  {"protocol": protocol, "closed": False, "forced": False}) from None
            forced = True
            abort()
            if waiter.done() and waiter.exception() is not None:
                waiter = asyncio.create_task(wait_closed())
            try:
                await confirm(_ABORT_TIMEOUT)
            except Exception:
                raise RemoteError("connection_close_unconfirmed", "Local connection did not confirm closure after abort",
                                  {"protocol": protocol, "closed": False, "forced": True}) from None
        return {"closed": True, "forced": forced, "protocol": protocol}
    finally:
        if not waiter.done():
            waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)


async def _close_ssh(conn: asyncssh.SSHClientConnection):
    conn.close()
    try:
        result = await _await_connection_closed(conn.wait_closed, conn.abort, "ssh")
    finally:
        jump = getattr(conn, "_rmg_jump", None)
        if jump is not None:
            jump_result = await _close_ssh(jump)
            conn._rmg_jump = None
            if "result" in locals():
                result["forced"] = result["forced"] or jump_result["forced"]
                result["jump_closed"] = True
    return result


async def _close_ssh_channel(process):
    process.close()
    return await _await_connection_closed(process.wait_closed, process.channel.abort, "ssh_channel")


async def connect_ssh(target: dict[str, Any], *, _route="target") -> asyncssh.SSHClientConnection:
    """Connect with explicit, strict known-hosts verification and a bounded timeout."""
    known_hosts = target.get("known_hosts")
    if known_hosts is None:
        known_hosts = str(Path.home() / ".ssh" / "known_hosts")
    if not isinstance(known_hosts, str) or not known_hosts.strip():
        raise RemoteError("invalid_config", "known_hosts must name a nonempty file")
    known_hosts = str(Path(known_hosts).expanduser())
    if not Path(known_hosts).is_file():
        raise enrich(RemoteError("host_key_untrusted", "known_hosts file does not exist; add verified host keys first"), "host_key", route=_route, actions=["verify_host_key_out_of_band", "update_verified_known_hosts"])
    options: dict[str, Any] = {
        "known_hosts": known_hosts,
        "encoding": target.get("encoding", "utf-8"),
        "connect_timeout": float(target.get("connect_timeout", 15)),
    }
    for name in ("username", "client_keys"):
        if target.get(name) is not None:
            options[name] = target[name]
    if "client_keys" in options:
        options["client_keys"] = [str(Path(p).expanduser()) for p in options["client_keys"]]
        if any(not Path(p).is_file() for p in options["client_keys"]):
            raise enrich(RemoteError("credential_missing", "A referenced SSH private-key file is missing"), "credentials", route=_route, actions=["inspect_client_keys_path"])
    for source, dest in (("password_env", "password"), ("passphrase_env", "passphrase")):
        try:
            value = _secret(target, source)
        except RemoteError as exc:
            raise enrich(exc, "credentials", route=_route, actions=["set_referenced_credential", "restart_daemon_after_reviewing_sessions"])
        if value is not None:
            options[dest] = value
    if target.get("ssh_config") is not None:
        options["config"] = [str(Path(p).expanduser()) for p in target["ssh_config"]]
    elif target.get("jump") or target.get("proxy"):
        options["config"] = []
    trace = [{"stage": "tcp", "state": "started", "observed_at": time.time()}]
    stage = "tcp"
    class Observer(asyncssh.SSHClient):
        def connection_made(self, conn):
            nonlocal stage
            trace.append({"stage": "tcp", "state": "pass", "observed_at": time.time()})
            stage = "host_key"
        def begin_auth(self, username):
            nonlocal stage
            trace.append({"stage": "host_key", "state": "pass", "observed_at": time.time()})
            stage = "authentication"
        def auth_completed(self):
            trace.append({"stage": "authentication", "state": "pass", "observed_at": time.time()})
    options["client_factory"] = Observer
    jump = sock = None
    try:
        async with asyncio.timeout(options["connect_timeout"]):
            if target.get("jump"):
                jump = await connect_ssh(target["jump"], _route="jump")
                options["tunnel"] = jump
            if target.get("proxy"):
                stage = "proxy"
                sock = await proxy_socket(target["proxy"], target["host"], int(target.get("port", 22)), options["connect_timeout"])
                options["sock"] = sock
                trace.append({"stage": "proxy", "state": "pass", "observed_at": time.time()})
                stage = "tcp"
            conn = await asyncssh.connect(target["host"], int(target.get("port", 22)), **options)
            conn._rmg_jump = jump
            conn._rmg_diagnostic = diagnostic("authentication", route=_route, trace=trace)
            return conn
    except RemoteError as exc:
        raise enrich(exc, stage, route=_route, trace=trace)
    except (OSError, asyncssh.Error, TimeoutError, ValueError) as exc:
        raise _error(exc, "SSH connection", stage=stage, route=_route, trace=trace) from None
    finally:
        if "conn" not in locals():
            if sock is not None:
                sock.close()
            if jump is not None:
                await _close_ssh(jump)


class Terminal:
    """An owned terminal connection. EOF is the only reason read returns empty."""

    def __init__(self, reader: Any, writer: Any, *, conn: Any = None, process: Any = None,
                 byte_encoding: str | None = None, borrowed_ssh: bool = False):
        self.reader = reader
        self.writer = writer
        self.conn = conn
        self._borrowed_ssh = borrowed_ssh
        self.process = process
        self.initial_output = ""
        self.login_ready = False
        self.login_tail = ""
        self._closed = False
        self._close_lock = asyncio.Lock()
        self.close_result = None
        self._close_transport = None
        self._close_socket = None
        if conn is None:
            self._remember_telnet_transport()
        self._secrets: list[str] = []
        self._pending = ""
        self.byte_encoding = byte_encoding
        self._decoder = codecs.getincrementaldecoder(byte_encoding)(errors="replace") if byte_encoding else None
        self._capture = None
        self._capture_pending = b""

    def set_capture(self, callback):
        """Capture application bytes after authentication, with known secrets removed.

        Telnet negotiation and SSH framing are not application output. This is
        not a network capture and never promises to identify unknown secrets.
        """
        self._capture = callback
        self._capture_pending = b""

    def _capture_bytes(self, data: bytes, *, final=False):
        if not self._capture or not self.byte_encoding:
            return
        payload = self._capture_pending + data
        secrets = [secret.encode(self.byte_encoding, errors="replace") for secret in self._secrets if secret]
        for secret in sorted(secrets, key=len, reverse=True):
            payload = payload.replace(secret, b"[REDACTED]")
        keep = 0
        for secret in secrets:
            for n in range(1, min(len(secret), len(payload) + 1)):
                if payload.endswith(secret[:n]):
                    keep = max(keep, n)
        if final:
            if keep:
                payload = payload[:-keep] + b"[REDACTED]"
            self._capture_pending = b""
        else:
            self._capture_pending = payload[-keep:] if keep else b""
            payload = payload[:-keep] if keep else payload
        if payload:
            self._capture(payload, {"source": "terminal_application_bytes", "encoding": self.byte_encoding,
                                    "redaction": "known_secrets", "byte_exact_except_redactions": True})

    def _redact(self, data: str, *, eof: bool = False) -> str:
        text = self._pending + data
        self._pending = ""
        for secret in sorted(self._secrets, key=len, reverse=True):
            text = text.replace(secret, "[REDACTED]")
        if not eof:
            hold = max((n for secret in self._secrets for n in range(1, len(secret))
                        if text.endswith(secret[:n])), default=0)
            if hold:
                text, self._pending = text[:-hold], text[-hold:]
        elif any(secret.startswith(text) for secret in self._secrets) and text:
            text = "[REDACTED]"
        return text

    async def read(self, n: int = 4096) -> str:
        try:
            while True:
                data = await self.reader.read(n)
                eof = not data
                if self._decoder is not None:
                    self._capture_bytes(data, final=eof)
                    data = self._decoder.decode(data, final=eof)
                safe = self._redact(data, eof=eof)
                if safe or eof:
                    return safe
        except (OSError, asyncssh.Error, UnicodeError) as exc:
            raise _error(exc, "Terminal read", unknown=True) from None

    async def write(self, data: str) -> None:
        if self._closed:
            raise RemoteError("session_closed", "Terminal is closed")
        try:
            self.writer.write(data.encode(self.byte_encoding) if self.byte_encoding else data)
            await self.writer.drain()
        except (OSError, asyncssh.Error, UnicodeError) as exc:
            raise _error(exc, "Terminal write", unknown=True) from None

    async def resize(self, cols: int, rows: int) -> None:
        if not (1 <= cols <= 65535 and 1 <= rows <= 65535):
            raise RemoteError("invalid_argument", "Terminal dimensions must be between 1 and 65535")
        if self.process is None:
            raise RemoteError("unsupported", "Dynamic Telnet resize is not supported; reconnect with cols/rows")
        self.process.change_terminal_size(cols, rows)

    def _remember_telnet_transport(self):
        # The peer can close first. telnetlib3 then clears writer.transport
        # before we request cleanup, even if the underlying transport is draining.
        if self._close_transport is None:
            self._close_transport = getattr(self.writer, "transport", None) or getattr(self.writer, "_transport", None)
        if self._close_socket is None and hasattr(self._close_transport, "get_extra_info"):
            self._close_socket = self._close_transport.get_extra_info("socket")

    async def close(self):
        async with self._close_lock:
            if self._closed:
                return self.close_result
            self._capture_bytes(b"", final=True)
            if self._borrowed_ssh:
                result = await _close_ssh_channel(self.process)
            elif self.conn is not None:
                result = await _close_ssh(self.conn)
            else:
                self._remember_telnet_transport()
                abort = getattr(self._close_transport, "abort", None) or getattr(self.writer, "abort", None)
                self.writer.close()
                async def wait_closed():
                    if hasattr(self.writer, "wait_closed"):
                        await self.writer.wait_closed()
                result = await _await_connection_closed(wait_closed, abort, "telnet", sock=self._close_socket)
            self._closed = True
            self.close_result = result
            self._close_transport = self._close_socket = None
            return result


async def _login(terminal: Terminal, target: dict[str, Any]) -> None:
    """Observe bounded login rules; never replay a node on an observation timeout."""
    from .connection_routes import validate_login
    flow = target.get("login_flow")
    steps = target.get("login_steps", [])
    try:
        validate_login(steps, flow)
    except (ValueError, TypeError, regex.error) as exc:
        raise RemoteError("invalid_config", "Invalid bounded login flow") from exc
    if not flow and not steps:
        return
    nodes = {node["id"]: node for node in flow["steps"]} if flow else {
        str(i): {**step, "id": str(i), "next": str(i + 1) if i + 1 < len(steps) else None}
        for i, step in enumerate(steps)}
    current = flow["start"] if flow else "0"
    max_steps = flow.get("max_steps", 32) if flow else len(steps)
    timeout = flow.get("timeout", 60) if flow else min(300, sum(float(s.get("timeout", 15)) for s in steps))
    buffer = transcript = ""
    trace = []
    # Register every referenced credential before reading, including echoes split
    # between network frames. Unresolved references fail without login input.
    for node in nodes.values():
        if node.get("send_env") or node.get("send_ref"):
            try:
                secret = _secret(node, "send_env")
            except RemoteError as exc:
                raise enrich(exc, "credentials", actions=["set_referenced_credential"])
            if secret and secret not in terminal._secrets:
                terminal._secrets.append(secret)
    try:
        async with asyncio.timeout(timeout):
            for visit in range(max_steps):
                node = nodes[current]
                patterns = node.get("branches") or [{"expect": node["expect"], "next": node.get("next")}]
                compiled = [(regex.compile(item["expect"]), item.get("next")) for item in patterns]
                async with asyncio.timeout(float(node.get("timeout", 15))):
                    while True:
                        matches = [(match, edge) for pattern, edge in compiled if (match := pattern.search(buffer, timeout=0.05))]
                        if matches:
                            match, edge = min(matches, key=lambda item: item[0].start())
                            buffer = buffer[match.end():]
                            break
                        data = await terminal.read()
                        if not data:
                            raise RemoteError("login_failed", "Terminal closed before the expected login prompt")
                        buffer = (buffer + data)[-65536:]
                        transcript = (transcript + data)[-65536:]
                    trace.append({"stage": "login", "node": current, "state": "matched", "observed_at": time.time()})
                    if "send_env" in node or "send_ref" in node or "send" in node:
                        value = _secret(node, "send_env") if ("send_env" in node or "send_ref" in node) else str(node["send"])
                        await terminal.write((value or "") + ("\r\n" if node.get("newline", True) else ""))
                        trace.append({"stage": "login", "node": current, "state": "input_sent", "observed_at": time.time()})
                    if node.get("finish") or edge is None:
                        terminal.initial_output = transcript
                        # A final observation can establish input readiness, but
                        # sending the last password cannot. Do not inspect old,
                        # already answered password prompts as current state.
                        terminal.login_ready = not any(key in node for key in ("send", "send_env", "send_ref"))
                        terminal.login_tail = (match.group() if terminal.login_ready else "") + buffer
                        terminal.login_diagnostic = diagnostic("login", trace=trace, evidence=transcript)
                        terminal.diagnostic = terminal.login_diagnostic
                        return
                    current = edge
            raise RemoteError("login_step_limit", "Login flow exceeded its traversal limit")
    except (RemoteError, TimeoutError) as exc:
        error = exc if isinstance(exc, RemoteError) else RemoteError("timeout", "Login observation timed out")
        trace.append({"stage": "login", "node": current, "state": "failed", "code": error.code, "observed_at": time.time()})
        error.details["diagnostic"] = diagnostic("login", evidence=transcript, trace=trace,
                                                actions=["inspect_login_trace", "patch_login_rules", "recheck_connection"])
        raise error from None


async def open_terminal(target: dict[str, Any], command: str | None = None, *, capture_bytes: bool = False) -> Terminal:
    terminal = None
    conn = None
    phase = "tcp"
    routed_login = bool(target.get("login_steps") or target.get("login_flow"))
    try:
        if target.get("protocol", "ssh") == "ssh":
            conn, borrowed = await _acquire_ssh(target)
            phase = "terminal"
            async with asyncio.timeout(float(target.get("connect_timeout", 15))):
                process = await conn.create_process(
                    None if routed_login else command, term_type=target.get("term_type", "xterm"),
                    term_size=(int(target.get("cols", 80)), int(target.get("rows", 24))),
                    stderr=asyncssh.STDOUT,
                    **({"encoding": None} if capture_bytes else {}),
                )
            terminal = Terminal(process.stdout, process.stdin, conn=conn, process=process, borrowed_ssh=borrowed,
                                byte_encoding=target.get("encoding", "utf-8") if capture_bytes else None)
        elif target["protocol"] == "telnet":
            async with asyncio.timeout(float(target.get("connect_timeout", 15))):
                reader, writer = await telnetlib3.open_connection(
                    target["host"], int(target.get("port", 23)),
                    encoding=False if capture_bytes else target.get("encoding", "utf-8"), encoding_errors="replace",
                    term=target.get("term_type", "xterm"),
                    cols=int(target.get("cols", 80)), rows=int(target.get("rows", 24)),
                    connect_minwait=0.05, connect_maxwait=0.5,
                )
            terminal = Terminal(reader, writer,
                                byte_encoding=target.get("encoding", "utf-8") if capture_bytes else None)
        else:
            raise RemoteError("invalid_config", "Protocol must be ssh or telnet")
        from .redact import target_secrets
        terminal._secrets.extend(target_secrets(target))
        phase = "login"
        await _login(terminal, target)
        if target.get("protocol") == "telnet" or routed_login:
            report_connected(target, "terminal")
        if (target.get("protocol") == "telnet" or routed_login) and command is not None:
            phase = "command"
            await terminal.write(command + "\r\n")
        return terminal
    except BaseException as exc:
        if terminal is not None:
            await terminal.close()
        elif conn is not None and not borrowed:
            await _close_ssh(conn)
        if isinstance(exc, (OSError, asyncssh.Error, TimeoutError, UnicodeError)):
            raise _error(exc, "Terminal connection", stage=phase, unknown=command is not None and phase in ("terminal", "command")) from None
        raise


_POSIX_SHELL_CANDIDATES = ("/bin/sh", "/usr/bin/sh")
_BUSYBOX_SHELL_CANDIDATES = ("/bin/busybox", "/usr/bin/busybox", "/sbin/busybox",
                             "/usr/sbin/busybox", "/opt/debug/busybox")


def _telnet_shell_command(command: str) -> str:
    """Use the declared login shell to find a subprocess shell, without writes.

    Embedded debug logins may omit sh from PATH even though a normal shell or
    a BusyBox sh applet is installed. Keep the usual sh -c execution unchanged;
    only fill in that missing command, inside an isolated subshell. Never retry
    a business command based on its exit code (127 can be its actual result).
    """
    shells = " ".join(shlex.quote(path) for path in _POSIX_SHELL_CANDIDATES)
    busyboxes = " ".join(shlex.quote(path) for path in _BUSYBOX_SHELL_CANDIDATES)
    return (
        "( if ! command -v sh >/dev/null 2>&1; then "
        "_rmg_shell_binary=''; "
        f"for _rmg_shell_candidate in {shells}; do "
        'if test -x "$_rmg_shell_candidate" && "$_rmg_shell_candidate" -c : >/dev/null 2>&1; then '
        '_rmg_shell_binary=$_rmg_shell_candidate; break; fi; done; '
        'if test -n "$_rmg_shell_binary"; then '
        'sh() { "$_rmg_shell_binary" "$@"; }; '
        "else _rmg_shell_path_busybox=$(command -v busybox 2>/dev/null); "
        f'for _rmg_shell_candidate in "$_rmg_shell_path_busybox" {busyboxes}; do '
        'test -n "$_rmg_shell_candidate" || continue; '
        '_rmg_shell_applets=$("$_rmg_shell_candidate" --list 2>/dev/null) || continue; '
        # Match an exact applet line, not ash, sha256sum or a filename suffix.
        'case "\n$_rmg_shell_applets\n" in *\'\nsh\n\'*) '
        'if "$_rmg_shell_candidate" sh -c : >/dev/null 2>&1; then '
        '_rmg_shell_binary=$_rmg_shell_candidate; break; fi;; esac; done; '
        'if test -z "$_rmg_shell_binary"; then '
        "printf '%s\\n' 'No usable POSIX sh was found in PATH, standard shell paths, or BusyBox; command was not executed.'; "
        'exit 127; fi; sh() { "$_rmg_shell_binary" sh "$@"; }; fi; fi; '
        f"sh -c {shlex.quote(command)} )"
    )


_LOGIN_PROMPT = re.compile(r"(?:^|[\r\n])[^\r\n]{0,120}?(?:login|user(?:name)?|password|用户名|密码)\s*[:：]\s*\Z", re.I)
_SHELL_PROMPT = re.compile(r"(?:^|[\r\n])[^\r\n]{0,240}[#$%][ \t]*\Z")
_CLP_PROMPT = re.compile(r"(?:^|[\r\n])(?:iBMC|openUBMC):/[-]?>[ \t]*\Z", re.I)
_BARE_PERCENT_PROMPT = re.compile(r"(?:^|[\r\n])[ \t]*%[ \t]*\Z")
_OTHER_PROMPT = re.compile(r"(?:^|[\r\n])[^\r\n]{0,240}>[ \t]*\Z")
_ANSI_PROMPT = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


def is_bare_percent_prompt(output):
    return bool(_BARE_PERCENT_PROMPT.search(_ANSI_PROMPT.sub("", output)))


def terminal_prompt(output):
    visible = _ANSI_PROMPT.sub("", output)
    for kind, pattern in (("login", _LOGIN_PROMPT), ("management_cli", _CLP_PROMPT),
                          ("application", _OTHER_PROMPT), ("application", _BARE_PERCENT_PROMPT),
                          ("shell_candidate", _SHELL_PROMPT)):
        if pattern.search(visible):
            return kind
    return None


async def _confirm_terminal_shell(terminal: Terminal, timeout: float) -> None:
    """Prove POSIX execution on this exact new channel before real work.

    A prompt only establishes readiness to receive a short read-only nonce. A
    complete, independently emitted nonce line is the proof, never an echo or
    another connection's capabilities. Unknown/silent entries receive no input.
    """
    details = {"phase": "shell_probe", "business_input": "not_sent",
               "diagnostic": {"stage": "shell_probe", "business_input": "not_sent"},
               "advice": "Check this connection's login steps and final prompt. For a known Linux Shell, explicitly select posix; keep dedicated frontends unknown."}
    buffer = getattr(terminal, "login_tail", "")[-65536:]
    ready = getattr(terminal, "login_ready", False)
    nonce = uuid.uuid4().hex
    marker = f"__RMG_AUTO_{nonce}__"
    probe = f"rmg_probe={nonce}; case \"$rmg_probe\" in {nonce}) printf '\\n__RMG_AUTO_%s__\\n' \"$rmg_probe\";; esac"
    try:
        async with asyncio.timeout(min(float(timeout), 10)):
            while True:
                kind = terminal_prompt(buffer)
                if kind == "login":
                    raise RemoteError("login_required", "The terminal is still waiting for login credentials; no shell input was sent", details)
                if kind in ("management_cli", "application"):
                    raise RemoteError("shell_not_confirmed", "Management or application prompt; no shell input was sent", details)
                if ready or kind == "shell_candidate":
                    break
                chunk = await terminal.read()
                if not chunk:
                    raise RemoteError("shell_not_confirmed", "The terminal closed before an input prompt was observed", details)
                buffer = (buffer + chunk)[-65536:]
            await terminal.write(probe + "\r\n")
            output = ""
            while True:
                chunk = await terminal.read()
                if not chunk:
                    raise RemoteError("shell_not_confirmed", "The terminal closed before POSIX execution was confirmed", details)
                output += chunk
                if len(output.encode("utf-8")) > 65536:
                    raise RemoteError("shell_not_confirmed", "Shell verification exceeded its bounded output limit", details)
                if re.search(r"(?:^|\r?\n)" + re.escape(marker) + r"\r?\n", output):
                    return
    except TimeoutError:
        raise RemoteError("shell_not_confirmed", "POSIX shell execution was not confirmed before the observation timeout", details) from None
    except RemoteError as exc:
        raise RemoteError(exc.code, exc.message, {**exc.details, **details}) from exc


async def run_command(target: dict[str, Any], command: str, timeout: float = 30,
                      input: str | None = None) -> dict[str, Any]:
    """Execute on a fresh channel, verifying auto mode on that same terminal.

    Telnet's stdout contains merged output. It cannot supply a separate stderr.
    This channel is never an application's existing interactive terminal.
    """
    if (target.get("protocol", "ssh") == "telnet" or target.get("login_steps")
            or target.get("login_flow") or target.get("shell") == "auto"):
        if target.get("shell") not in ("posix", "auto"):
            raise RemoteError("unsupported", "Terminal command execution requires shell='auto' or 'posix'")
        if input is not None and ("\x00" in input or (input and not input.endswith("\n"))):
            raise RemoteError("invalid_argument", "Telnet stdin must be text ending in LF and contain no NUL")
        terminal = await open_terminal(target)
        token = uuid.uuid4().hex
        begin = f"__RM_BEGIN_{token}__"
        end = f"__RM_END_{token}__"
        # A literal full marker never occurs in the sent line, so terminal echo
        # cannot be confused with a marker emitted after shell execution.
        execute = _telnet_shell_command(command)
        prefix = f"printf '\\n__RM_BEGIN_%s__\\n' {shlex.quote(token)}; "
        suffix = f"printf '\\n__RM_END_%s__:%s\\n' {shlex.quote(token)} \"$?\""
        if input is not None:
            delimiter = "__RM_STDIN_" + uuid.uuid4().hex + "__"
            while delimiter in input:
                delimiter = "__RM_STDIN_" + uuid.uuid4().hex + "__"
            # Parse the suffix before consuming the heredoc. This prevents a
            # separately echoed status command from contaminating captured output.
            line = prefix + execute + f" <<'{delimiter}'; " + suffix + f"\n{input}{delimiter}\n"
        else:
            line = prefix + execute + "; " + suffix
        output = ""
        output_size = 0
        try:
            if target.get("shell") == "auto":
                await _confirm_terminal_shell(terminal, timeout)
            async with asyncio.timeout(timeout):
                await terminal.write(line + "\r\n")
                pattern = re.compile(r"(?:^|\r?\n)" + re.escape(end) + r":([0-9]+)\r?\n")
                while True:
                    chunk = await terminal.read()
                    if not chunk:
                        raise RemoteError("connection_lost", "Command channel closed before exit status",
                                          {"outcome": "unknown"})
                    output_size += len(chunk.encode("utf-8"))
                    if output_size > COMMAND_OUTPUT_LIMIT:
                        raise _output_limit()
                    output += chunk
                    start = re.search(r"(?:^|\r?\n)" + re.escape(begin) + r"\r?\n", output)
                    if start and (match := pattern.search(output, start.end())):
                        return {"stdout": output[start.end():match.start()], "stderr": "",
                                "exit_code": int(match[1]), "stderr_merged": True}
        except (TimeoutError, OSError, asyncssh.Error) as exc:
            raise _error(exc, "Command", unknown=True) from None
        finally:
            await terminal.close()
    conn, borrowed = await _acquire_ssh(target)
    process = None
    try:
        async with asyncio.timeout(timeout):
            process = await conn.create_process(command)
            output_size = 0

            async def collect(reader):
                nonlocal output_size
                chunks = []
                while chunk := await reader.read(65536):
                    # Both readers run on the same event loop; the combined
                    # budget is updated before any await or append. UTF-8 bytes
                    # bound decoded output even for non-ASCII target encodings.
                    output_size += len(chunk.encode("utf-8"))
                    if output_size > COMMAND_OUTPUT_LIMIT:
                        raise _output_limit()
                    chunks.append(chunk)
                return "".join(chunks)

            async def feed_input():
                if input is not None:
                    for offset in range(0, len(input), 65536):
                        process.stdin.write(input[offset:offset + 65536])
                        await process.stdin.drain()
                    process.stdin.write_eof()

            # Drain stdout and stderr concurrently while feeding stdin. Waiting
            # for one stream before reading the other can deadlock a remote
            # process once the unread SSH stream exhausts its receive window.
            tasks = [asyncio.create_task(collect(process.stdout)),
                     asyncio.create_task(collect(process.stderr)),
                     asyncio.create_task(feed_input())]
            try:
                stdout, stderr, _ = await asyncio.gather(*tasks)
                await process.wait_closed()
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        exit_code = process.exit_status if process.exit_status is not None and process.exit_status >= 0 else None
        return {"stdout": stdout, "stderr": stderr, "exit_code": exit_code,
                "exit_signal": process.exit_signal, "outcome": "completed" if exit_code is not None else "unknown"}
    except (TimeoutError, OSError, asyncssh.Error, UnicodeError) as exc:
        raise _error(exc, "Command", unknown=True) from None
    finally:
        if not borrowed:
            await _close_ssh(conn)
        elif process is not None:
            await _close_ssh_channel(process)


def file_endpoint(target):
    """Public SSH destination derived from the transport's actual resolver."""
    if target.get("allowed_actions") is not None and "transfer" not in target["allowed_actions"]:
        return {"available": False, "reason": "action_denied"}
    try:
        resolved = _transfer_target(target)
    except RemoteError as exc:
        return {"available": False, "reason": exc.code}
    return {"available": True, "protocol": "ssh", "host": resolved.get("host"),
            "port": resolved.get("port") or 22, "username": resolved.get("username")}


def _transfer_target(target: dict[str, Any]) -> dict[str, Any]:
    if target.get("protocol", "ssh") == "telnet" and not target.get("transfer"):
        raise RemoteError("unsupported", "Telnet has no file channel; configure an SSH transfer endpoint")
    if (target.get("login_steps") or target.get("login_flow")) and not target.get("transfer"):
        raise enrich(RemoteError("transfer_endpoint_required", "Menu login cannot establish an SFTP destination; configure an independent SSH transfer endpoint"), "sftp", actions=["configure_separate_transfer_endpoint"])
    merged = dict(target)
    if target.get("protocol") == "telnet":
        merged.pop("port", None)
    if target.get("transfer"):
        independent = target.get("protocol") == "telnet" or target.get("login_steps") or target.get("login_flow")
        if independent and not target["transfer"].get("host"):
            raise enrich(RemoteError("transfer_endpoint_required", "Independent transfer endpoint must explicitly name its host"), "sftp")
        for field in (("login_steps", "login_flow", "jump", "proxy", "port", "shell") if independent else ("login_steps", "login_flow")):
            merged.pop(field, None)
    merged.update(target.get("transfer") or {})
    merged["protocol"] = "ssh"
    if target.get("transfer"):
        merged.setdefault("shell", "unknown" if merged.get("login_steps") or merged.get("login_flow") else "posix")
    return merged


async def list_remote_files(target: dict[str, Any], path: str = "/") -> dict[str, Any]:
    """Read one bounded SFTP directory without executing commands or following entries."""
    if (not isinstance(path, str) or not path.startswith("/") or len(path) > 4096
            or any(ord(char) < 32 or ord(char) == 127 for char in path)):
        raise RemoteError("invalid_path", "Remote directory must be an absolute path without control characters")
    path = "/" + posixpath.normpath(path).lstrip("/")
    resolved = _transfer_target(target)
    conn = await connect_ssh(resolved)
    try:
        async with asyncio.timeout(30):
            try:
                sftp = await conn.start_sftp_client()
            except (OSError, asyncssh.Error) as exc:
                raise _error(exc, "Directory listing", stage="sftp") from None
            try:
                report_connected(target, "file")
                attrs = await sftp.lstat(path)
                if attrs.type != asyncssh.FILEXFER_TYPE_DIRECTORY:
                    raise RemoteError("unsafe_path", "Select a directory, not a symlink or special file")
                entries = []
                truncated = False
                async for entry in sftp.scandir(path):
                    name = entry.filename
                    if name in (".", ".."):
                        continue
                    if (not isinstance(name, str) or not name or len(name) > 4096 or "/" in name
                            or any(ord(char) < 32 or ord(char) == 127 for char in name)):
                        raise RemoteError("unsafe_path", "The server returned an invalid directory entry")
                    if len(entries) == 500:
                        truncated = True
                        break
                    kind = {
                        asyncssh.FILEXFER_TYPE_DIRECTORY: "directory",
                        asyncssh.FILEXFER_TYPE_REGULAR: "file",
                        asyncssh.FILEXFER_TYPE_SYMLINK: "symlink",
                    }.get(entry.attrs.type, "other")
                    entries.append({"name": name, "path": posixpath.join(path, name), "kind": kind,
                                    "size": entry.attrs.size, "modified": entry.attrs.mtime})
                entries.sort(key=lambda item: (item["kind"] != "directory", item["name"].casefold(), item["name"]))
                return {"path": path, "parent": posixpath.dirname(path) or "/",
                        "entries": entries, "truncated": truncated}
            finally:
                sftp.exit()
    except RemoteError:
        raise
    except asyncssh.SFTPNoSuchFile:
        raise RemoteError("not_found", "Remote directory does not exist") from None
    except asyncssh.SFTPPermissionDenied:
        raise RemoteError("permission_denied", "Remote account cannot read this directory") from None
    except (OSError, asyncssh.Error, TimeoutError) as exc:
        raise _error(exc, "Directory listing", stage="sftp") from None
    finally:
        await _close_ssh(conn)


def _check_download_size(size: int | None, max_bytes: int | None) -> None:
    if max_bytes is not None and size is not None and size > max_bytes:
        raise RemoteError("file_too_large", "File exceeds the allowed download size",
                          {"limit_bytes": max_bytes})


def _hash_local(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(131072), b""):
            digest.update(chunk)
    return digest.hexdigest()


async def _hash_remote(sftp: Any, path: str, max_bytes: int | None = None) -> str:
    digest, _ = await _remote_digest_size(sftp, path, max_bytes)
    return digest


async def _remote_digest_size(sftp, path, max_bytes=None):
    digest = hashlib.sha256()
    size = 0
    async with _open_sftp_file(sftp, path, "rb") as stream:
        while chunk := await stream.read(131072):
            size += len(chunk)
            _check_download_size(size, max_bytes)
            digest.update(chunk)
    return digest.hexdigest(), size


@contextlib.asynccontextmanager
async def _open_sftp_file(sftp: Any, path: str, mode: str):
    stream = await sftp.open(path, mode)
    try:
        yield stream
    finally:
        # SFTPClientFile.__aexit__ waits for the peer's CLOSE reply without a
        # timeout. A stalled server must not defeat task cancellation. Closing
        # the owned SSH connection releases remaining remote handles instead.
        if not asyncio.current_task().cancelling():
            await asyncio.wait_for(stream.close(), 3)


def local_transfer_path(value) -> Path:
    """Keep the caller's selected path intact and reject link traversal at any level."""
    path = Path(value) if isinstance(value, (str, Path)) else None
    if path is None or not path.is_absolute() or "\x00" in str(path):
        raise RemoteError("invalid_path", "Specify an absolute local transfer path", {"business_input": "not_sent"})
    for component in (*reversed(path.parents), path):
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise RemoteError("invalid_path", "The selected local transfer path cannot be inspected",
                              {"business_input": "not_sent"}) from exc
        if stat.S_ISLNK(info.st_mode) or (os.name == "nt" and info.st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT):
            raise RemoteError("unsafe_path", "Select a local transfer path without symbolic links or junctions",
                              {"business_input": "not_sent"})
    return path


def _destination_changed(**observed):
    return RemoteError("destination_changed", "接收文件在确认后已变化，请重新核对。", observed)


def _publish_local(temporary: Path, destination: Path, overwrite: bool, *, expected_destination_sha256=None) -> None:
    local_transfer_path(destination)
    if overwrite:
        with _LOCAL_PUBLICATIONS[hash(destination) % len(_LOCAL_PUBLICATIONS)]:
            if expected_destination_sha256 is not None:
                from .workflow_package import open_project_file
                if not destination.is_file() or destination.is_symlink():
                    raise _destination_changed()
                with open_project_file(destination, portable=False) as stream:
                    size = os.fstat(stream.fileno()).st_size
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                if digest != expected_destination_sha256:
                    raise _destination_changed(destination_sha256=digest, destination_bytes=size)
            if destination.is_symlink() or destination.is_dir():
                raise RemoteError("unsafe_path", "Refusing to replace a symlink or directory")
            os.replace(temporary, destination)
    else:
        try:
            os.link(temporary, destination)
        except FileExistsError:
            raise RemoteError("already_exists", "Download destination already exists") from None
        temporary.unlink()


def _safe_local_name(name: str) -> bool:
    """Refuse path traversal and Windows device aliases in server-supplied names."""
    if (not name or name in (".", "..") or any(char in name for char in '/\\:<>"|?*')
            or any(ord(char) < 32 for char in name) or name.endswith((".", " "))):
        return False
    stem = name.split(".", 1)[0].upper()
    return stem not in {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} and not re.fullmatch(
        r"(?:COM|LPT)[1-9\u00b9\u00b2\u00b3]", stem)


def _progress(callback, transferred, total, phase, remote):
    if callback is not None:
        callback({"bytes_transferred": transferred, "total_bytes": total, "phase": phase, "path": remote})


async def _sftp_file(sftp: Any, local: Path, remote: str, direction: str, overwrite: bool,
                     progress=None, *, max_bytes: int | None = None, expected_destination_sha256=None,
                     expected_source_sha256=None) -> dict[str, Any]:
    local_transfer_path(local)
    temporary_remote = remote + ".remote-mng-" + uuid.uuid4().hex + ".partial"
    temporary_local = local.with_name(local.name + ".remote-mng-" + uuid.uuid4().hex + ".partial")
    if direction == "upload":
        if local.is_symlink() or not local.is_file():
            raise RemoteError("unsafe_path", "Upload source must be a regular file, not a symlink")
        attrs = await sftp.lstat(remote) if await sftp.lexists(remote) else None
        if expected_destination_sha256 is not None and (not attrs or attrs.type != asyncssh.FILEXFER_TYPE_REGULAR):
            raise _destination_changed()
        if attrs and not overwrite:
            raise RemoteError("already_exists", "Remote destination already exists")
        if attrs and (attrs.type != asyncssh.FILEXFER_TYPE_REGULAR):
            raise RemoteError("unsafe_path", "Remote destination must be a regular file")
        try:
            digest = hashlib.sha256()
            size = 0
            before = local.stat()
            total = before.st_size
            _progress(progress, 0, total, "transferring", remote)
            async with _open_sftp_file(sftp, temporary_remote, "xb") as dest:
                with local.open("rb") as source:
                    while chunk := source.read(131072):
                        digest.update(chunk)
                        size += len(chunk)
                        await dest.write(chunk)
                        _progress(progress, size, total, "transferring", remote)
            after = local.stat()
            if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
                raise RemoteError("source_changed", "Upload source changed during transfer; temporary data was not published")
            expected = digest.hexdigest()
            if expected_source_sha256 is not None and expected != expected_source_sha256:
                raise RemoteError("source_changed", "本次待传文件与确认时的内容不同，已保留接收文件。")
            _progress(progress, size, total, "verifying", remote)
            if await _hash_remote(sftp, temporary_remote) != expected:
                raise RemoteError("verification_failed", "Uploaded file SHA-256 differs")
            if overwrite:
                # Server must support atomic replacement. No remove-then-rename fallback.
                key = (asyncio.get_running_loop(), posixpath.normpath(remote))
                async with _REMOTE_PUBLICATIONS.setdefault(key, asyncio.Lock()):
                    if expected_destination_sha256 is not None:
                        try:
                            if (await sftp.lstat(remote)).type != asyncssh.FILEXFER_TYPE_REGULAR:
                                raise _destination_changed()
                            digest, old_size = await _remote_digest_size(sftp, remote)
                        except (asyncssh.SFTPNoSuchFile, asyncssh.SFTPNoSuchPath):
                            raise _destination_changed() from None
                        if digest != expected_destination_sha256:
                            raise _destination_changed(destination_sha256=digest, destination_bytes=old_size)
                    await sftp.posix_rename(temporary_remote, remote)
            else:
                try:
                    await sftp.rename(temporary_remote, remote)
                except (asyncssh.SFTPFileAlreadyExists, asyncssh.SFTPFailure):
                    # SFTP v3 often replies FAILURE for a no-replace rename collision.
                    # The continued presence of our unique staged file proves it was never published.
                    if await sftp.lexists(temporary_remote) and await sftp.lexists(remote):
                        raise RemoteError("already_exists", "Remote destination already exists") from None
                    raise
            _progress(progress, size, total, "completed", remote)
            return {"bytes": size, "sha256": expected}
        finally:
            if not asyncio.current_task().cancelling():
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(sftp.remove(temporary_remote), 3)
    attrs = await sftp.lstat(remote)
    if attrs.type != asyncssh.FILEXFER_TYPE_REGULAR:
        raise RemoteError("unsafe_path", "Download source must be a regular file, not a symlink")
    _check_download_size(attrs.size, max_bytes)
    if (local.exists() or local.is_symlink()) and not overwrite:
        raise RemoteError("already_exists", "Download destination already exists")
    if not local.parent.is_dir():
        raise RemoteError("invalid_path", "Download parent directory does not exist")
    try:
        digest = hashlib.sha256()
        size = 0
        _progress(progress, 0, attrs.size, "transferring", remote)
        with temporary_local.open("xb") as dest:
            async with _open_sftp_file(sftp, remote, "rb") as source:
                while chunk := await source.read(131072):
                    _check_download_size(size + len(chunk), max_bytes)
                    digest.update(chunk)
                    dest.write(chunk)
                    size += len(chunk)
                    _progress(progress, size, attrs.size, "transferring", remote)
        expected = digest.hexdigest()
        _progress(progress, size, attrs.size, "verifying", remote)
        if await asyncio.to_thread(_hash_local, temporary_local) != expected:
            raise RemoteError("verification_failed", "Downloaded file SHA-256 differs")
        if await _hash_remote(sftp, remote, max_bytes=max_bytes) != expected:
            raise RemoteError("verification_failed", "Remote file changed during download")
        size = temporary_local.stat().st_size
        await asyncio.to_thread(_publish_local, temporary_local, local, overwrite)
        _progress(progress, size, attrs.size, "completed", remote)
        return {"bytes": size, "sha256": expected}
    finally:
        with contextlib.suppress(OSError):
            temporary_local.unlink()


async def _legacy_scp(conn: Any, target: dict[str, Any], local: Path, remote: str,
                      direction: str, overwrite: bool, recursive: bool, progress=None,
                      *, max_bytes: int | None = None) -> dict[str, Any]:
    local_transfer_path(local)
    if recursive:
        raise RemoteError("unsupported", "Recursive legacy SCP is not supported; use SFTP or upload an archive")
    if target.get("shell", "posix") != "posix":
        raise RemoteError("unsupported", "Legacy SCP safety checks require a POSIX remote shell")
    quoted = shlex.quote(remote)
    temporary_remote = remote + ".remote-mng-" + uuid.uuid4().hex + ".partial"
    temporary_local = local.with_name(local.name + ".remote-mng-" + uuid.uuid4().hex + ".partial")
    qtemp = shlex.quote(temporary_remote)
    def on_progress(_source, _dest, copied, total):
        _check_download_size(total, max_bytes)
        _check_download_size(copied, max_bytes)
        _progress(progress, copied, total, "transferring", remote)
    if direction == "upload":
        if local.is_symlink() or not local.is_file():
            raise RemoteError("unsafe_path", "Upload source must be a regular file")
        preflight = await conn.run(f"if [ -L {quoted} ] || [ -d {quoted} ]; then exit 21; "
                                   f"elif [ -e {quoted} ]; then exit 20; fi", check=False)
        if preflight.exit_status == 21:
            raise RemoteError("unsafe_path", "Refusing to overwrite a symlink or directory")
        if preflight.exit_status == 20 and not overwrite:
            raise RemoteError("already_exists", "Remote destination already exists")
        if preflight.exit_status not in (0, 20):
            raise RemoteError("transport_error", "SCP preflight failed")
        try:
            # AsyncSSH sends the remote SCP path verbatim in an SSH command.
            # Quote explicitly, both for spaces and to prevent shell expansion.
            await asyncssh.scp(local, (conn, shlex.quote(temporary_remote)), progress_handler=on_progress)
            # -T prevents a concurrently created destination directory from
            # changing the meaning to "copy inside this directory". Systems
            # lacking this option fail safely instead of using a racy fallback.
            publish = f"mv -fT {qtemp} {quoted}" if overwrite else f"ln -T {qtemp} {quoted}"
            result = await conn.run(publish, check=False)
            if result.exit_status != 0:
                raise RemoteError("publish_failed", "SCP upload publication failed; destination was not confirmed",
                                  {"outcome": "unknown"})
            _progress(progress, local.stat().st_size, local.stat().st_size, "completed", remote)
            return {"bytes": local.stat().st_size, "verification": "not_performed", "protocol": "scp"}
        finally:
            if not asyncio.current_task().cancelling():
                with contextlib.suppress(Exception):
                    await conn.run(f"rm -f {qtemp}", check=False, timeout=5)
    if (local.exists() or local.is_symlink()) and not overwrite:
        raise RemoteError("already_exists", "Download destination already exists")
    preflight = await conn.run(f"[ ! -L {quoted} ] && [ -f {quoted} ]", check=False)
    if preflight.exit_status != 0:
        raise RemoteError("unsafe_path", "SCP download requires a regular remote file")
    if max_bytes is not None:
        measured = await conn.run(f"wc -c < {quoted}", check=False)
        raw_size = measured.stdout.strip()
        if measured.exit_status != 0 or not re.fullmatch(r"[0-9]{1,20}", raw_size):
            raise RemoteError("unsupported", "Bounded SCP download requires a readable file size; use SFTP")
        _check_download_size(int(raw_size), max_bytes)
    try:
        # SCP announces the total size before each file. Its public progress
        # callback runs after the first block, so cap that block as well. A
        # changed/incorrect size therefore cannot write more than the limit.
        options = {"block_size": min(65536, max_bytes)} if max_bytes is not None else {}
        await asyncssh.scp((conn, shlex.quote(remote)), temporary_local, progress_handler=on_progress, **options)
        size = temporary_local.stat().st_size
        _check_download_size(size, max_bytes)
        await asyncio.to_thread(_publish_local, temporary_local, local, overwrite)
        _progress(progress, size, size, "completed", remote)
        return {"bytes": size, "verification": "not_performed", "protocol": "scp"}
    finally:
        with contextlib.suppress(OSError):
            temporary_local.unlink()


async def transfer(target: dict[str, Any], local_path: str, remote_path: str,
                   direction: str = "upload", protocol: str = "sftp", overwrite: bool = False,
                   recursive: bool = False,
                   progress: Callable[[dict], None] | None = None, *, concurrency: int = 1,
                   conflict: str | None = None, resume: bool = False,
                   max_bytes: int | None = None, expected_destination_sha256: str | None = None,
                   expected_source_sha256: str | None = None) -> dict[str, Any]:
    """Transfer to an exact destination path, with explicit opt-in replacement.

    SFTP verifies each file with SHA-256. Recursive transfer can partially finish;
    it does not delete destination files absent from the source. Legacy SCP has
    no end-to-end checksum and is explicitly reported as not verified.
    """
    if direction not in ("upload", "download") or protocol not in ("sftp", "scp"):
        raise RemoteError("invalid_argument", "direction must be upload/download and protocol sftp/scp")
    if not isinstance(concurrency, int) or isinstance(concurrency, bool) or not 1 <= concurrency <= 8:
        raise RemoteError("invalid_argument", "SFTP concurrency must be in [1,8]")
    if conflict not in (None, "error", "overwrite", "skip-identical"):
        raise RemoteError("invalid_argument", "Conflict policy must be error, overwrite, or skip-identical")
    if overwrite and conflict not in (None, "overwrite"):
        raise RemoteError("invalid_argument", "overwrite conflicts with the explicit conflict policy")
    conflict = conflict or ("overwrite" if overwrite else "error")
    if expected_destination_sha256 is not None and (
        not isinstance(expected_destination_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_destination_sha256)
        or direction != "upload" or protocol != "sftp" or recursive or resume or concurrency != 1 or conflict != "overwrite"
    ):
        raise RemoteError("invalid_argument", "确认覆盖需要单文件 SFTP 上传和有效的目标 SHA-256。")
    if expected_source_sha256 is not None and (expected_destination_sha256 is None
            or not isinstance(expected_source_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_source_sha256)):
        raise RemoteError("invalid_argument", "确认覆盖需要有效的源文件和目标文件 SHA-256。")
    if max_bytes is not None:
        if type(max_bytes) is not int or max_bytes <= 0:
            raise RemoteError("invalid_argument", "max_bytes must be a positive integer")
        if direction != "download" or recursive or resume or concurrency != 1 or conflict == "skip-identical":
            raise RemoteError("unsupported", "Bounded download supports one file without resume or recursive transfer")
    if protocol == "scp" and (resume or concurrency != 1 or conflict == "skip-identical"):
        raise RemoteError("unsupported", "Verified resume and concurrency require SFTP")
    if not remote_path or "\x00" in remote_path or "\n" in remote_path or "\r" in remote_path:
        raise RemoteError("invalid_path", "Remote path is empty or contains control characters")
    if not remote_path.startswith("/"):
        # Exact absolute paths also prevent legacy tools from treating names as options.
        raise RemoteError("invalid_path", "Remote transfer path must be absolute")
    resolved = _transfer_target(target)
    local = local_transfer_path(local_path)
    conn = await connect_ssh(resolved)
    manifest = []
    try:
        async with asyncio.timeout(float(target.get("transfer_timeout", 3600))):
            if protocol == "scp":
                result = await _legacy_scp(conn, resolved, local, remote_path, direction, conflict == "overwrite", recursive,
                                           progress, max_bytes=max_bytes)
                report_connected(target, "file")
            else:
                try:
                    sftp = await conn.start_sftp_client()
                except (OSError, asyncssh.Error) as exc:
                    raise _error(exc, "SFTP channel", stage="sftp") from None
                try:
                    report_connected(target, "file")
                    if max_bytes is not None:
                        result = await _sftp_file(sftp, local, remote_path, direction, conflict == "overwrite",
                                                  progress, max_bytes=max_bytes)
                    else:
                        from .transfer_batch import transfer_batch
                        result = await transfer_batch(sftp, local, remote_path, direction, recursive, conflict, resume,
                                                      concurrency, progress, conn, manifest.extend,
                                                      expected_destination_sha256, expected_source_sha256)
                    result.update({"protocol": "sftp", "verification": "sha256"})
                finally:
                    # The owning connection is closed below. Avoid waiting
                    # indefinitely for an unresponsive peer's channel-close reply.
                    sftp.exit()
            result.update({"direction": direction, "local_path": str(local), "remote_path": remote_path})
            return result
    except RemoteError as exc:
        if manifest:
            exc.details.setdefault("manifest", manifest)
        raise
    except (OSError, asyncssh.Error, TimeoutError) as exc:
        error = _error(exc, "File transfer", unknown=True)
        if manifest:
            error.details["manifest"] = [{**item, "state": "unknown" if item["state"] == "running" else "not_started" if item["state"] == "pending" else item["state"]} for item in manifest]
        raise error from None
    finally:
        await _close_ssh(conn)

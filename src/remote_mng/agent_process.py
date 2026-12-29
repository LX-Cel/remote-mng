"""Run one local CLI, with either separate pipes or an independent native terminal.

The owner decides what is allowed to run, sets the deadline and caps its transcript.
The transport never interprets a prompt, retries input, or runs a shell command.
"""
from __future__ import annotations

import asyncio
import codecs
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import os
from pathlib import Path
import sys
import threading

if os.name == "nt":
    from .agent_process_windows import Child
else:
    from .agent_process_posix import Child


class TerminalLineTooLong(ValueError):
    """A cooked terminal would silently drop bytes from a single line."""


def _check_size(cols: int, rows: int):
    if not (type(cols) is int and type(rows) is int and 1 <= cols <= 1000 and 1 <= rows <= 600):
        raise ValueError("Invalid local terminal size")


def _environment(env: dict[str, str]):
    # Start from the caller's allowlist. Never reintroduce daemon credentials.
    env = dict(env)
    # Both directions use UTF-8, including pipes on Windows where Python
    # otherwise falls back to the system ANSI code page. Change only the child.
    env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    if os.name == "posix":
        locale = env.get("LC_ALL") or env.get("LC_CTYPE") or env.get("LANG", "")
        if "utf8" not in locale.lower().replace("-", ""):
            env["LC_ALL" if env.get("LC_ALL") else "LC_CTYPE"] = "C.UTF-8"
    if getattr(sys, "frozen", False):
        if "LD_LIBRARY_PATH" in env:
            env.pop("LD_LIBRARY_PATH")
            if original := env.get("LD_LIBRARY_PATH_ORIG"):
                env["LD_LIBRARY_PATH"] = original
        for key in list(env):
            if key.startswith(("_PYI_", "_MEIPASS")):
                del env[key]
    return env


async def _join_after_cancel(operation):
    # An executor call already accepted by the OS cannot be cancelled. Multiple
    # cancellation sources (timeout, Stop and dashboard shutdown) must never
    # detach it from the code responsible for closing its process or descriptor.
    while not operation.done():
        try:
            await asyncio.shield(operation)
        except asyncio.CancelledError:
            continue
    return operation.result()


class Process:
    """A single, exclusively owned process tree. wait() includes the final output."""

    def __init__(self, child: Child, pool: ThreadPoolExecutor, interactive: bool,
                 on_output: Callable[[str, str], None], stdin: bytes, *, duplex=False):
        self._child = child
        self._pool = pool
        self._interactive = interactive
        self._duplex = duplex
        self._callback = on_output
        self._loop = asyncio.get_running_loop()
        self._closed = threading.Event()
        self._writes = asyncio.Lock()
        self._failure: Exception | None = None
        self._stopping = None
        self._completion = self._loop.create_task(self._run(stdin))

    def _call(self, fn, *args):
        return self._loop.run_in_executor(self._pool, fn, *args)

    def _stop(self):
        if not self._closed.is_set() and self._stopping is None:
            self._stopping = self._call(self._child.stop)

    async def _read(self, name, fd):
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        while True:
            try:
                data = await self._call(self._child.read, fd)
            except OSError as exc:
                self._failure = self._failure or exc
                self._stop()
                return
            text = decoder.decode(data, final=not data)
            if text and self._failure is None:
                try:
                    self._callback(name, text)
                except Exception as exc:
                    # ConPTY must be drained even on callback failure or output overflow.
                    self._failure = exc
                    self._stop()
            if not data:
                return

    def _feed(self, data: bytes):
        try:
            if data:
                self._child.write(data)
        except BrokenPipeError:
            pass  # A rejected request may exit with an explanation before reading stdin.
        finally:
            self._child.close_input()

    async def _run(self, stdin: bytes):
        readers = [asyncio.create_task(self._read(name, fd))
                   for name, fd in self._child.outputs.items()]
        feed = None if self._interactive or self._duplex else self._call(self._feed, stdin)
        try:
            status = await self._call(self._child.wait)
            self._closed.set()
            await asyncio.gather(*readers)
            if feed is not None:
                await feed
            if self._failure is not None:
                raise self._failure
            return status
        finally:
            self._closed.set()
            # No write may outlive its fd, even when its original waiter was cancelled.
            async with self._writes:
                self._child.close()
            self._pool.shutdown(wait=False)

    async def _send(self, fn, *args):
        async with self._writes:
            if self._closed.is_set() or self._stopping:
                raise BrokenPipeError("The Agent terminal is closed")
            operation = self._call(fn, *args)
            try:
                await asyncio.shield(operation)
            except asyncio.CancelledError:
                self._stop()
                await _join_after_cancel(asyncio.gather(operation, return_exceptions=True))
                raise

    def _write(self, data):
        if os.name == "posix" and not self._child.accepts_input(data):
            raise TerminalLineTooLong("Canonical terminal input exceeds 4095 bytes per line")
        self._child.write(data)

    async def write(self, text: str):
        data = text.encode("utf-8")
        if len(data) > 1024 * 1024:
            raise ValueError("Agent input too large")
        if self._duplex:
            await self._send(self._child.write, data)
        elif self._interactive:
            await self._send(self._write, data)
        else:
            raise ValueError("This Agent is not interactive")

    async def resize(self, cols: int, rows: int):
        _check_size(cols, rows)
        if not self._interactive:
            raise ValueError("This Agent is not interactive")
        await self._send(self._child.resize, cols, rows)

    async def wait(self) -> int:
        return await asyncio.shield(self._completion)

    async def close(self):
        self._stop()
        tasks = [self._completion]
        if self._stopping is not None:
            tasks.append(self._stopping)
        cleanup = asyncio.gather(*tasks, return_exceptions=True)
        try:
            outcomes = await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            await _join_after_cancel(cleanup)
            raise
        for outcome in outcomes:
            # wait() reports output-processing failures. Idempotent cleanup
            # must not obscure them when it runs in the caller's finally block.
            if isinstance(outcome, BaseException) and outcome is not self._failure:
                raise outcome


async def spawn(argv: list[str], *, cwd: Path, env: dict[str, str], interactive: bool,
                on_output: Callable[[str, str], None], stdin: str | None = None,
                cols: int = 100, rows: int = 28, duplex: bool = False) -> Process:
    """Start a resolved executable without shell expansion or implicit terminal input."""
    _check_size(cols, rows)
    if not argv or not Path(argv[0]).is_absolute() or any("\0" in arg for arg in argv):
        raise ValueError("Expected an absolute Agent executable and valid arguments")
    if duplex and (interactive or stdin is not None):
        raise ValueError("Duplex pipes require explicit input and no PTY")
    if interactive and stdin is not None:
        raise ValueError("Interactive input needs explicit confirmation")
    data = (stdin or "").encode("utf-8")
    if len(data) > 1024 * 1024:
        raise ValueError("Agent input too large")
    # Blocking pipes, ConPTY and process waits require independent workers. Keep
    # them out of the shared daemon executor, including under high concurrency.
    pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="agent-cli")
    loop = asyncio.get_running_loop()
    with ExitStack() as stack:
        stack.callback(pool.shutdown, wait=False)
        launching = loop.run_in_executor(pool, Child, list(argv), cwd, _environment(env),
                                         interactive, cols, rows)
        try:
            child = await asyncio.shield(launching)
        except asyncio.CancelledError:
            # The OS may have accepted the launch even though HTTP went away.
            child = await _join_after_cancel(launching)
            process = Process(child, pool, interactive, lambda *_: None, b"")
            await process.close()
            raise
        process = Process(child, pool, interactive, on_output, data, duplex=duplex)
        stack.pop_all()
        return process

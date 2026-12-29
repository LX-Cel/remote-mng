"""Bounded, on-demand JSON-RPC workers. No shell, inherited credentials or implicit retries."""
from __future__ import annotations

import asyncio
from contextlib import suppress
import os
from pathlib import Path
import runpy
import secrets
import sys
import tempfile

from ..agent_process import _join_after_cancel, spawn
from ..errors import RemoteError
from .contract import MAX_MESSAGE, decode, encode, filename, keys, require

IDLE_SECONDS = 30
MAX_WORKERS = 6


def frozen_worker():
    """Execute a local entry point in a *child* of the bundled interpreter."""
    root = Path.cwd()
    entry = root / filename(sys.argv[2])
    sys.path.insert(0, str(root))
    sys.dont_write_bytecode = True
    runpy.run_path(str(entry), run_name="__main__")
    return 0


def runtime_program(runtime):
    """Check prerequisites without starting a worker or consulting relative PATH entries."""
    if runtime["type"] == "declarative":
        return None
    sandbox = runtime.get("isolation") == "sandbox"
    if sandbox and (not sys.platform.startswith("linux") or not os.access("/usr/bin/bwrap", os.X_OK)):
        raise RemoteError("extension_sandbox_missing", "Sandbox mode requires Linux bubblewrap")
    if runtime["language"] == "node":
        name = "node.exe" if os.name == "nt" else "node"
        for folder in (["/usr/bin"] if sandbox else os.get_exec_path()):
            path = Path(folder) / name
            if not path.is_absolute() or os.name == "nt" and str(path).startswith("\\\\"):
                continue
            if path.is_file() and os.access(path, os.X_OK):
                return str(path)
        raise RemoteError("extension_runtime_missing", "The manager cannot find Node.js on its executable path")
    if runtime["language"] == "python":
        if sandbox and not os.access("/usr/bin/python3", os.X_OK):
            raise RemoteError("extension_runtime_missing", "Sandbox mode requires /usr/bin/python3")
        return "/usr/bin/python3" if sandbox else sys.executable
    return None


def command(root, runtime):
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "SystemRoot") if key in os.environ}
    env.update(HOME=str(root), USERPROFILE=str(root), TEMP=str(root), TMP=str(root),
               TMPDIR=str(root), PATH=os.defpath, RMG_EXTENSION_API="1")
    entry = runtime["entry"]
    program = runtime_program(runtime)
    language = runtime["language"]
    sandbox = runtime.get("isolation") == "sandbox"
    if language == "python":
        if getattr(sys, "frozen", False) and not sandbox:
            env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
            if os.name == "nt":
                from ..runtime import windows_launch
                program = windows_launch(program, root).get("executable", program)
            argv = [program, "_extension_worker", entry]
        else:
            argv = [program, "-I", "-B", "-u", "-X", "utf8", "-c",
                    "import runpy,sys; sys.path.insert(0,'.'); runpy.run_path(sys.argv[1],run_name='__main__')",
                    entry]
    elif language == "node":
        argv = [program, "./" + entry]
    else:
        argv = [str(root / entry)]
    if sandbox:
        # No host home, sockets, external network, installed state or inherited services.
        # Fail closed when the requested OS boundary is not available.
        bwrap = Path("/usr/bin/bwrap")
        if language == "native":
            argv = ["/app/" + entry]
        env.update(HOME="/tmp", TMP="/tmp", TEMP="/tmp", TMPDIR="/tmp", USERPROFILE="/tmp")
        options = [str(bwrap), "--unshare-all", "--die-with-parent", "--new-session",
                   "--ro-bind", "/usr", "/usr", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
        for directory in ("/bin", "/lib", "/lib64"):
            if Path(directory).exists():
                options += ["--ro-bind", directory, directory]
        argv = [*options, "--ro-bind", str(root), "/app", "--chdir", "/app", "--", *argv]
    return argv, env


class Worker:
    def __init__(self, package):
        self.package = package
        self.process = self.exited = self.directory = None
        self.idle = None
        self.queue = asyncio.Queue(64)
        self.buffer = ""
        self.busy = False
        self.received = 0

    def output(self, channel, text):
        self.received += len(text)
        if not self.busy or self.received > 2 * MAX_MESSAGE:
            raise RemoteError("extension_protocol", "Unexpected or oversized worker output")
        if channel != "stdout":
            return  # No stderr is copied into logs, errors or user-visible results.
        self.buffer += text
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            self.queue.put_nowait(line)
        if len(self.buffer) > MAX_MESSAGE:
            raise RemoteError("extension_protocol", "Message size exceeded")

    async def start(self):
        self.directory = tempfile.TemporaryDirectory(prefix="rmg-ext-")
        root = Path(self.directory.name)
        pending = asyncio.create_task(asyncio.to_thread(self.package.materialize, root))
        try:
            await asyncio.shield(pending)
        except asyncio.CancelledError:
            await _join_after_cancel(pending)
            raise
        argv, env = command(root, self.package.spec["runtime"])
        self.process = await spawn(argv, cwd=root, env=env, interactive=False, duplex=True,
                                   on_output=self.output)
        self.exited = asyncio.create_task(self.process.wait())

    async def send(self, **payload):
        await self.process.write(encode({"jsonrpc": "2.0", **payload}).decode() + "\n")

    async def receive(self):
        message = asyncio.create_task(self.queue.get())
        try:
            await asyncio.wait([message, self.exited], return_when=asyncio.FIRST_COMPLETED)
            if not message.done():
                raise RemoteError("extension_exited", "Worker exited before returning a result")
            reply = decode(message.result())
            require(isinstance(reply, dict) and reply.get("jsonrpc") == "2.0", "Invalid RPC reply")
            return reply
        finally:
            message.cancel()

    async def invoke(self, payload, read, progress):
        self.received = 0
        if self.process is None:
            await self.start()
        require(self.queue.empty() and not self.buffer, "Unexpected worker reply")
        nonce = secrets.token_hex(16)
        await self.send(id=nonce, method="action.invoke", params=payload)
        for _ in range(128):
            obj = await self.receive()
            if obj.get("id") == nonce:
                if "error" in obj:
                    raise RemoteError("extension_failed", "Extension reported that the action failed")
                keys(obj, {"id", "jsonrpc", "result"}, ["result"])
                return obj["result"]
            params = obj.get("params")
            require(isinstance(params, dict) and params.get("request") == nonce)
            if obj.get("method") == "progress" and "id" not in obj:
                progress(params.get("percent"), params.get("message", ""))
            elif obj.get("method") == "read" and type(obj.get("id")) is int:
                await self.send(id=obj["id"], result=await read(params.get("permission")))
            else:
                raise RemoteError("extension_permission", "Unsupported host operation")
        raise RemoteError("extension_protocol", "Too many worker messages")

    async def close(self):
        if self.idle:
            self.idle.cancel()
        if self.process:
            with suppress(Exception):
                await self.process.close()
            await asyncio.gather(self.exited, return_exceptions=True)
            self.process = None
        if self.directory:
            await asyncio.to_thread(self.directory.cleanup)
            self.directory = None


class Workers:
    """Keep a warm process per capability and scope, with bounded aggregate resource use."""
    def __init__(self):
        self.live = {}
        self.stopping = set()

    def retire(self, key):
        worker = self.live.pop(key, None)
        if worker:
            task = asyncio.create_task(worker.close())
            self.stopping.add(task)
            task.add_done_callback(self.stopping.discard)
            return task

    async def call(self, package, payload, read, progress):
        key = (package.digest, payload["action"], encode(payload["context"]))
        worker = self.live.get(key)
        if worker and worker.busy:
            raise RemoteError("extension_busy", "This action is already running for this context")
        if worker and worker.exited and worker.exited.done():
            self.retire(key)
            worker = None
        if not worker:
            if len(self.live) >= MAX_WORKERS:
                spare = next((k for k, w in self.live.items() if not w.busy), None)
                if spare is None:
                    raise RemoteError("extension_busy", "All workers are busy")
                self.retire(spare)
            self.live[key] = worker = Worker(package)
        if worker.idle:
            worker.idle.cancel()
        worker.busy = True
        reuse = False
        try:
            async with asyncio.timeout(package.spec["runtime"].get("timeout", 30)):
                output = await worker.invoke(payload, read, progress)
            reuse = True
            return output
        except TimeoutError:
            raise RemoteError("extension_timeout", "Worker exceeded its time limit") from None
        except (OSError, ValueError):
            raise RemoteError("extension_process", "Check the extension entry and its runtime") from None
        finally:
            worker.busy = False
            if reuse:
                worker.idle = asyncio.get_running_loop().call_later(IDLE_SECONDS, self.retire, key)
            else:
                task = self.retire(key)
                if task:
                    await asyncio.shield(task)

    async def close(self):
        for key in list(self.live):
            self.retire(key)
        await asyncio.gather(*self.stopping, return_exceptions=True)

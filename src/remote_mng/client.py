"""Authenticated loopback RPC, with coordinated daemon startup and no mutation retry."""
from __future__ import annotations

import asyncio
import csv
import json
import os
import socket
from pathlib import Path
import subprocess

from .errors import RemoteError
from . import request_journal
from .session_identity import cli_source, session_source
from . import __version__
from .identity import DISTRIBUTION_STAMP
from .runtime import command_prefix, home_path, subprocess_environment, process_context, wait_process_exit


# Normal readiness is detected immediately. Leave room for a slow cold start
# and a final authenticated probe inside the editor's 45-second start budget.
STARTUP_TIMEOUT = 40


def _startup_pending():
    return RemoteError("daemon_unreachable", "Manager startup is not yet confirmed. Check server status.",
                       {"stage": "startup"})


def runtime_dir(home: Path) -> Path:
    path = home / "runtime"
    first = not path.exists()
    path.mkdir(mode=0o700, exist_ok=True)
    if os.name == "nt" and first:
        # Protect bearer credentials on Windows too: chmod alone does not set a DACL.
        flags = subprocess.CREATE_NO_WINDOW
        identity = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True,
                                  check=True, creationflags=flags)
        sid = next(csv.reader(identity.stdout.decode(errors="replace").splitlines()))[1]
        if not sid.startswith("S-1-"):
            raise RemoteError("runtime_permissions", "Could not determine the current user SID")
        result = subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F"],
                                capture_output=True, creationflags=flags)
        if result.returncode:
            raise RemoteError("runtime_permissions", "Could not restrict runtime directory permissions")
    return path


class Client:
    short_lived = False

    def __init__(self, home=None, autostart=True):
        self.home = home_path(home)
        self.autostart = autostart
        self.runtime = runtime_dir(self.home)
        self.info_path = self.runtime / "server.json"
        self.caller = None

    def info(self):
        try:
            data = json.loads(self.info_path.read_text(encoding="utf-8"))
            if not isinstance(data["port"], int) or not 0 < data["port"] < 65536 or not data["token"]:
                return None
            if data.get("distribution_stamp", "") != DISTRIBUTION_STAMP:
                raise RemoteError("distribution_mismatch", "Select a manager owned by this distribution")
            return data
        except (OSError, ValueError, KeyError, TypeError):
            return None

    @staticmethod
    async def _post(info, body, timeout):
        """One-shot CLI transport. Always direct to loopback, no proxy, redirect or retry."""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as stream:
            async with asyncio.timeout(timeout):
                stream.setblocking(False)
                await asyncio.get_running_loop().sock_connect(stream, ("127.0.0.1", info["port"]))
                stream.settimeout(timeout)
                try:
                    return await asyncio.to_thread(Client._exchange, stream, info, body)
                except asyncio.CancelledError:
                    # Interrupt a pending read before asyncio.run joins its executor.
                    # The manager retains the original operation and its receipt.
                    try:
                        stream.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    raise

    @staticmethod
    def _exchange(stream, info, body):
        import http.client

        conn = http.client.HTTPConnection("127.0.0.1", info["port"])
        conn.sock = stream
        try:
            conn.request("POST", "/rpc", body=json.dumps(body).encode("utf-8"),
                         headers={"Authorization": "Bearer " + info["token"], "Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status != 200:
                raise RemoteError("daemon_rejected", f"Local daemon returned HTTP {response.status}")
            return json.loads(response.read())
        except http.client.HTTPException as exc:
            raise OSError("Local RPC transport failed") from exc
        finally:
            conn.close()

    async def request(self, info, method, params=None, timeout=90):
        body = {"method": method, "params": params or {}, **({"caller": self.caller} if self.caller else {})}
        try:
            if self.short_lived:
                payload = await self._post(info, body, timeout)
            else:
                payload = await self._async_post(info, body, timeout)
        except (TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RemoteError("daemon_unreachable", "Cannot reach the local daemon",
                              {"outcome": "unknown", "advice": "Query existing operation/job IDs before repeating a mutation"}) from exc
        if isinstance(payload, dict) and payload.get("ok") is True and "result" in payload:
            return payload["result"]
        if isinstance(payload, dict) and payload.get("ok") is False and isinstance(payload.get("error"), dict):
            err = payload["error"]
            raise RemoteError(err.get("code", "daemon_error"), err.get("message", "Local daemon error"), err.get("details"))
        raise RemoteError("daemon_receipt_unreadable", "The manager response did not confirm the request",
                          {"outcome": "unknown"})

    @staticmethod
    async def _async_post(info, body, timeout):
        import aiohttp

        try:
            async with aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=timeout)) as client:
                async with client.post(f"http://127.0.0.1:{info['port']}/rpc", allow_redirects=False,
                                       headers={"Authorization": f"Bearer {info['token']}"}, json=body) as response:
                    if response.status != 200:
                        raise RemoteError("daemon_rejected", f"Local daemon returned HTTP {response.status}")
                    return await response.json()
        except TimeoutError:
            # Some aiohttp timeout types also derive from ClientError.
            raise
        except aiohttp.ClientError as exc:
            raise OSError("Local RPC transport failed") from exc

    async def _probe(self, info):
        try:
            await self.request(info, "server.ping", timeout=2)
        except RemoteError as exc:
            # Older releases dispatch ping through the maintenance gate before
            # method lookup. Their authenticated status RPC works during rollback.
            if exc.code not in {"unknown_method", "update_in_progress"}:
                raise
            await self.request(info, "server.status", timeout=2)

    async def healthy(self, info, *, confirm_timeout=False):
        if not info:
            return False
        try:
            await self._probe(info)
            return True
        except RemoteError as exc:
            if not (confirm_timeout and exc.code == "daemon_unreachable" and isinstance(exc.__cause__, TimeoutError)):
                return False

        # Slow dispatch probes are distinct from a refused connection. Only the
        # read-only probe may be repeated, never the requested business RPC.
        unavailable = RemoteError("daemon_unreachable", "The original manager did not respond in time",
                                  {"stage": "health_check", "advice": "Check the original manager and request ID."})
        # A closed loopback port on Windows can hit the deadline before
        # reporting refusal. A dead owner must not block normal startup.
        pid = info.get("pid")
        exited = (os.name == "nt" and type(pid) is int and 0 < pid <= 0xFFFFFFFF
                  and await wait_process_exit(pid, timeout=0))
        self._check_update_gate()
        if self.info() != info:
            raise unavailable
        if exited:
            return False
        try:
            await self._probe(info)
        except RemoteError as exc:
            raise unavailable from exc
        self._check_update_gate()
        if self.info() != info:
            raise unavailable
        return True

    async def wait_for_start(self, process, *, deadline=None):
        """Only probe readiness. The caller owns the startup lock and the business request."""
        loop = asyncio.get_running_loop()
        if deadline is None:
            deadline = loop.time() + STARTUP_TIMEOUT
        while True:
            # Check registration first, including after a long pause in process scheduling.
            info = self.info()
            if info and await self.healthy(info):
                return info
            if process.poll() is not None or loop.time() >= deadline:
                return None
            await asyncio.sleep(0.1)

    async def ensure(self):
        self._check_update_gate()
        info = self.info()
        if await self.healthy(info, confirm_timeout=True):
            return info
        if not self.autostart:
            raise RemoteError("daemon_not_running", "Local daemon is not running")
        from filelock import FileLock, Timeout
        lock = FileLock(str(self.runtime / "startup.lock"), thread_local=False)
        deadline = asyncio.get_running_loop().time() + STARTUP_TIMEOUT
        try:
            await asyncio.to_thread(lock.acquire, timeout=STARTUP_TIMEOUT)
        except Timeout:
            self._check_update_gate()
            info = self.info()
            if info and await self.healthy(info):
                return info
            raise _startup_pending() from None
        try:
            self._check_update_gate()
            info = self.info()
            if await self.healthy(info, confirm_timeout=True):
                return info
            if asyncio.get_running_loop().time() >= deadline:
                raise _startup_pending()
            args = [*command_prefix(), "--home", str(self.home), "server", "run"]
            kwargs = {"stdin": subprocess.DEVNULL, "close_fds": True, "cwd": str(self.home),
                      "env": subprocess_environment(independent=True)}
            if os.name == "nt":
                from .runtime import windows_launch
                kwargs.update(windows_launch(args[0], self.home))
                kwargs["creationflags"] = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP |
                                           subprocess.CREATE_NO_WINDOW | subprocess.CREATE_BREAKAWAY_FROM_JOB)
            else:
                kwargs["start_new_session"] = True
            with (self.runtime / "daemon.log").open("ab") as log:
                try:
                    process = subprocess.Popen(args, stdout=log, stderr=log, **kwargs)
                except OSError as exc:
                    raise RemoteError("daemon_start_failed", "The independent daemon could not be created. Inspect the process error; when the host restricts independent processes, use a normal terminal.",
                                      {"reason": "process_creation_failed", "stage": "startup",
                                       "winerror": getattr(exc, "winerror", None),
                                       "errno": exc.errno, "process_context": process_context()}) from exc
            info = await self.wait_for_start(process, deadline=deadline)
            if info:
                return info
            if (exit_code := process.poll()) is None:
                raise _startup_pending()
            raise RemoteError("daemon_start_failed", "Local daemon exited before becoming ready",
                              {"exit_code": exit_code, "stage": "startup",
                               "log": str(self.runtime / "daemon.log")})
        finally:
            lock.release()

    def _check_update_gate(self):
        gate = self.runtime / "update-switch.json"
        if not gate.exists():
            return
        try:
            update_id = json.loads(gate.read_text(encoding="utf-8"))["id"]
        except (OSError, ValueError, KeyError):
            update_id = None
        if not update_id or os.environ.get("RMG_UPDATE_ID") != update_id:
            raise RemoteError("update_in_progress", "An update owns daemon startup. Query rmg update status; do not repeat remote commands.", {"update_id": update_id})

    async def call(self, method, params=None):
        if method == "operation.requests":
            return await asyncio.to_thread(request_journal.list_requests, self.runtime, self.caller or cli_source(), **(params or {}))
        # Reuse and handoff are lookups. Only an explicit additional shell
        # with its own ID is a recoverable start, just like session.open.
        open_shared = (method == "session.shared.ensure" and isinstance(params, dict)
                       and params.get("new") is True and params.get("request_id") is not None
                       and params.get("session_id") is None)
        if self.caller and (method in request_journal.STARTS or open_shared):
            params = dict(params or {})
            actor = session_source(params.get("source") or self.caller)
            start = "session.open" if open_shared else method
            request_id = await asyncio.to_thread(request_journal.reserve, self.runtime, start, params, actor)
            params["request_id"] = request_id
            try:
                return await self._call(method, params)
            except RemoteError as exc:
                raise RemoteError(exc.code, exc.message,
                                  {**exc.details, "request_id": request_id, "created_by": actor}) from exc
        try:
            return await self._call(method, params)
        except RemoteError as exc:
            if self.caller and method in {"operation.request.get", "file.request.get"} and exc.code == "not_found":
                record = await asyncio.to_thread(request_journal.unconfirmed, self.runtime, params["request_id"])
                if record is not None and (method == "operation.request.get" or record["kind"] == "transfer"):
                    return record
            raise

    async def _ready(self, method):
        info = await self.ensure()
        if method not in {"server.status", "server.stop"} and info.get("version") and info["version"] != __version__:
            raise RemoteError("daemon_version_mismatch", "The running daemon and installed CLI use different versions",
                              {"daemon_version": info["version"], "cli_version": __version__,
                               "advice": "Review active sessions before stopping and restarting the daemon. Remote durable jobs continue; ordinary terminals disconnect."})
        return info

    async def _call(self, method, params):
        info = None
        try:
            info = await self._ready(method)
            # A failed POST may have reached the daemon. Never retry automatically.
            return await self.request(info, method, params)
        except RemoteError as exc:
            if method != "extension.run" or not isinstance(params, dict):
                raise
            # Only failing before the POST proves this attempt was never sent.
            # A failed lookup says nothing about an earlier submission.
            details = {**exc.details, "request_id": params.get("request_id")}
            if info is None:
                details["business_input"] = "not_sent"
            raise RemoteError(exc.code, exc.message, details) from exc

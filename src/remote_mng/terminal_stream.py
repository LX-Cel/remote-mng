"""Bounded full-duplex channel for a single local console tab and terminal."""

from __future__ import annotations

import asyncio
import secrets
import time

from aiohttp import WSMsgType, web

from .console_http import (
    CONSOLE_HEADERS,
    console_name,
    console_result,
    parse_console_object,
    read_console_object,
)
from .errors import RemoteError
from .redact import public_record


PROTOCOL = "rmg.terminal.v1"
_CONTROLLER = web.RequestKey("live_controller", str)


class TerminalStreams:
    def __init__(self, manager):
        self.manager = manager
        self.tickets = {}
        self.sockets = set()

    def consume(self, request):
        """Called by the same-origin middleware, only on the local WebSocket route."""
        if request.query or request.headers.get("Upgrade", "").lower() != "websocket":
            return False
        protocols = [p.strip() for p in request.headers.get("Sec-WebSocket-Protocol", "").split(",")]
        if len(protocols) != 2 or protocols[0] != PROTOCOL:
            return False
        ticket = self.tickets.pop(protocols[1], None)
        if not ticket or ticket[0] <= time.monotonic() or ticket[1] != request.match_info["id"]:
            return False
        request[_CONTROLLER] = ticket[2]
        return True

    def install(self, app, controller, project, deliver, input_fields):
        async def grant(request):
            if request.query:
                raise web.HTTPBadRequest()
            await read_console_object(request, set(), limit=16)
            tab = controller(request)
            sid = console_name(request.match_info["id"], task=True)
            if sid not in self.manager.sessions:
                raise web.HTTPNotFound()
            now = time.monotonic()
            self.tickets = {k: v for k, v in self.tickets.items() if v[0] > now}
            if len(self.tickets) >= 128:
                raise web.HTTPTooManyRequests()
            key = secrets.token_urlsafe(32)
            prefix = self.manager.collaboration.typing.prepare(self.manager.sessions[sid], tab)
            self.tickets[key] = (now + 5, sid, tab)
            return console_result({"ticket": key, "input_prefix": prefix})

        async def connect(request):
            if len(self.sockets) >= 128 or self.manager.maintenance or self.manager.closing:
                raise web.HTTPServiceUnavailable()
            ws = web.WebSocketResponse(
                protocols=(PROTOCOL,), compress=False, heartbeat=15, max_msg_size=262144, timeout=2
            )
            ws.headers.update(CONSOLE_HEADERS)
            await ws.prepare(request)
            self.sockets.add(ws)
            try:
                await self._run(
                    ws, request.match_info["id"], request[_CONTROLLER], project, deliver, input_fields
                )
            finally:
                self.sockets.discard(ws)
            return ws

        async def shutdown(application):
            self.tickets.clear()
            await asyncio.gather(*(ws.close(code=1001) for ws in tuple(self.sockets)), return_exceptions=True)

        app.on_shutdown.append(shutdown)
        path = "/ui/api/sessions/{id}/live"
        app.router.add_post(path, grant)
        app.router.add_get(path, connect, name="terminal-live", allow_head=False)

    async def _run(self, ws, sid, tab, project, deliver, input_fields):
        # One outstanding read is one page of credit. A slow tab cannot grow
        # an output queue. Its next cursor always comes from a rendered page.
        reader = None
        last_seq = 0

        async def respond(seq, action, *args):
            try:
                payload = {"ok": True, "result": public_record(await action(*args))}
            except RemoteError as exc:
                payload = {"ok": False, "error": public_record(exc.as_dict())}
            except Exception:
                payload = {
                    "ok": False,
                    "error": {"code": "internal_error", "message": "Terminal status unavailable"},
                }
            try:
                await ws.send_json({"seq": seq, **payload})
            except (ConnectionError, RuntimeError):
                pass

        async def read(frame):
            result = await self.manager.collaboration.observe(
                sid,
                offset=frame.get("offset"),
                after_event=frame.get("after_event"),
                wait=frame.get("wait"),
                limit=65536,
                combine_direct=True,
            )
            return project(sid, tab, result)

        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    break
                try:
                    frame = parse_console_object(
                        msg.data, {"kind", "seq", "offset", "after_event", "wait", "params"}
                    )
                except RemoteError:
                    break
                seq = frame.get("seq")
                if type(seq) is not int or not last_seq < seq < 2**53:
                    break
                last_seq = seq
                if frame.get("kind") == "observe" and "params" not in frame:
                    if reader:
                        reader.cancel()
                        await asyncio.gather(reader, return_exceptions=True)
                    reader = asyncio.create_task(respond(seq, read, frame))
                elif frame.get("kind") == "input" and set(frame) == {"seq", "kind", "params"}:
                    params = frame["params"]
                    if not isinstance(params, dict) or set(params) - input_fields:
                        break
                    # Exactly the same lease, resource, receipt, and idle-takeover
                    # checks as HTTP. A lost reply does not cancel a started write.
                    await respond(seq, self._input, deliver, sid, tab, params)
                else:
                    break
        finally:
            if reader:
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
            await ws.close()

    async def _input(self, deliver, sid, tab, params):
        manager = self.manager
        if manager.maintenance or manager.closing:
            raise RemoteError("update_in_progress", "The manager is stopping", {"business_input": "not_sent"})
        task = asyncio.current_task()
        manager.active_requests += 1
        manager.request_tasks.add(task)
        try:
            return await deliver(sid, tab, params, live=True)
        finally:
            manager.active_requests -= 1
            manager.request_tasks.discard(task)

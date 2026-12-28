"""A revocable capability bound to one editor pipe and one existing terminal.

The daemon credential permits observation and asking for a decision. Only the
independently authenticated console can turn a pending request into a grant.
"""

from __future__ import annotations

import asyncio
import hmac
import re
import secrets
import socket
import time

from aiohttp import WSMsgType, web

from .console_http import console_name, parse_console_object, public_console_result, read_console_object
from .errors import RemoteError
from .redact import public_record
from .session_access import restrict_channel
from .session_collaboration import observed_state

ENVIRONMENTS = ("windows", "wsl", "ssh", "linux")
PROTOCOL = "rmg.editor.v1"
PAIR_SECONDS = 90


class EditorChannels:
    def __init__(self, manager, project, deliver, input_fields, control, fields, detach, audit):
        self.manager = manager
        self.project = project
        self.deliver = deliver
        self.input_fields = input_fields
        self.control = control
        self.fields = fields
        self.detach = detach
        self.audit = audit
        self.channels = set()
        self.revision = 0

    def summary(self):
        # The dashboard poll only needs counts. Window IDs, sessions and
        # short codes stay inside the authenticated review dialog.
        for channel in self.channels:
            channel.expire()
        return {"pending": sum(c.state == "pending" for c in self.channels),
                "paired": sum(c.state == "paired" for c in self.channels), "revision": self.revision}

    def install(self, app, token):
        async def index(request):
            channels = [c.describe() for c in self.channels]
            return public_console_result({"revision": self.revision,
                                          "channels": [c for c in channels if c["state"] in {"pending", "paired"}]})

        async def decide(request):
            data = await read_console_object(request, {"id", "action"}, limit=1024)
            channel = next((c for c in self.channels if c.request_id and c.request_id == data.get("id")), None)
            if channel is None:
                raise RemoteError("editor_expired", "连接已失效，请在原窗口重新申请。")
            return public_console_result(channel.decide(data.get("action")))

        async def connect(request):
            supplied = request.headers.get("Authorization", "")
            if ("Origin" in request.headers or request.query or not token or not supplied.isascii()
                    or not hmac.compare_digest(supplied, "Bearer " + token)
                    or request.headers.get("Sec-WebSocket-Protocol") != PROTOCOL):
                raise web.HTTPForbidden()
            if len(self.channels) >= 64 or self.manager.maintenance or self.manager.closing:
                raise web.HTTPServiceUnavailable()
            window = request.headers.get("X-Editor-Window", "")
            environment = request.headers.get("X-Editor-Environment")
            if not re.fullmatch("[0-9a-f]{16}", window) or environment not in ENVIRONMENTS:
                raise web.HTTPBadRequest()
            try:
                sid = console_name(request.match_info["id"], task=True)
                record = self.manager.session_get(sid)
            except RemoteError:
                raise web.HTTPNotFound() from None
            ws = web.WebSocketResponse(protocols=(PROTOCOL,), compress=False, heartbeat=15,
                                       max_msg_size=262144, timeout=2)
            await ws.prepare(request)
            channel = Channel(self, ws, record, window, environment)
            self.channels.add(channel)
            try:
                await channel.run()
            finally:
                self.channels.discard(channel)
                channel.invalidate("closed")
            return ws

        async def shutdown(application):
            channels = tuple(self.channels)
            for channel in channels:
                channel.invalidate("closed")
            await asyncio.gather(*(c.ws.close(code=1001) for c in channels), return_exceptions=True)

        app.on_shutdown.append(shutdown)
        app.router.add_get("/ui/api/editor-channels", index)
        app.router.add_post("/ui/api/editor-channels", decide)
        if token:
            app.router.add_get("/editor/v1/{id}", connect)


class Channel:
    def __init__(self, broker, ws, record, window, environment):
        self.broker = broker
        self.manager = broker.manager
        self.ws = ws
        self.sid, self.target = record["id"], record["target"]
        self.binding = (record.get("target_generation"), record.get("target_config_fingerprint"))
        self.window, self.environment = window, environment
        self.controller = secrets.token_urlsafe(32)
        self.state = "observing"
        self.request_id = self.code = None
        self.expires = 0

    def expire(self):
        if self.state == "pending" and time.monotonic() >= self.expires:
            self.invalidate("expired")

    def describe(self):
        self.expire()
        return {"id": self.request_id, "code": self.code, "state": self.state, "window": self.window,
                "host_kind": self.environment, "host": socket.gethostname(), "session": self.sid,
                "target": self.target, "remaining": max(0, round(self.expires - time.monotonic()))}

    def invalidate(self, state):
        if self.state in {"pending", "paired"}:
            self.broker.revision += 1
        self.state = state
        self.expires = 0
        self.broker.detach(self.sid, self.controller)

    def check(self):
        if self.ws.closed or self.manager.maintenance or self.manager.closing:
            raise RemoteError("editor_unavailable", "连接已关闭或正在更新，请核对原终端。")
        session = self.manager.session_get(self.sid)
        if not all(self.binding) or session["state"] != "open":
            raise RemoteError("session_disconnected", "此终端仅可查看。")
        if ((session["target"], session.get("target_generation"), session.get("target_config_fingerprint"))
                != (self.target, *self.binding)):
            raise RemoteError("target_binding_changed", "原终端的设备身份已改变。", {"business_input": "not_sent"})
        self.manager.target_check_binding(self.target, *self.binding)

    def ask(self):
        self.describe()
        self.check()
        if self.state in {"observing", "expired", "rejected", "revoked"}:
            self.controller = secrets.token_urlsafe(32)
            self.request_id = secrets.token_hex(16)
            self.code = secrets.token_hex(4).upper()
            self.state = "pending"
            self.broker.revision += 1
            self.expires = time.monotonic() + PAIR_SECONDS
            self.record("request")
        return self.describe()

    def record(self, action):
        self.broker.audit("editor." + action, None,
                          {"id": self.sid, "target": self.target, "request_id": self.request_id})

    def decide(self, action):
        self.describe()
        if self.state == "pending" and action == "approve":
            self.check()
            self.state = "paired"
            self.broker.revision += 1
            self.expires = 0
        elif self.state == "pending" and action == "reject":
            self.invalidate("rejected")
        elif self.state == "paired" and action == "revoke":
            self.invalidate("revoked")
        else:
            raise RemoteError("editor_expired", "申请状态已变，请刷新后核对。")
        self.record(action)
        return self.describe()

    async def handle(self, action, params):
        if action == "observe" and not set(params) - {"offset", "after_event", "wait"}:
            value = await self.manager.collaboration.observe(self.sid, limit=65536, combine_direct=True, **params)
            return self.broker.project(self.sid, self.controller, value)
        if action == "input-get" and set(params) == {"request_id"}:
            return self.manager.collaboration.input_receipt(self.sid, console_name(params["request_id"], task=True))
        if action == "pair" and not params:
            return self.ask()
        if action == "status" and not params:
            return self.describe()
        if self.state != "paired":
            raise RemoteError("editor_unpaired", "请先在已认证的控制台核对当前窗口。", {"business_input": "not_sent"})
        self.check()
        ticket = self.request_id

        def still_paired(sid):
            if self.ws.closed or sid != self.sid or self.state != "paired" or self.request_id != ticket:
                raise RemoteError("editor_unpaired", "此窗口授权已失效，本次操作未发送。", {"business_input": "not_sent"})
            if self.manager.maintenance or self.manager.closing:
                raise RemoteError("editor_unavailable", "正在更新，请核对原终端。", {"business_input": "not_sent"})

        task = asyncio.current_task()
        self.manager.active_requests += 1
        self.manager.request_tasks.add(task)
        try:
            with restrict_channel(still_paired):
                return await self.mutate(action, params)
        finally:
            self.manager.active_requests -= 1
            self.manager.request_tasks.discard(task)
            if self.state != "paired":
                # An interrupt already delivered before revocation may have
                # completed its receipt and published a late owner entry.
                self.broker.detach(self.sid, self.controller)

    async def mutate(self, action, params):
        if action == "input" and not set(params) - self.broker.input_fields:
            return await self.broker.deliver(self.sid, self.controller, params, live=True)
        if action in {"claim", "heartbeat", "resize", "release", "close", "interrupt", "shell-enable"}:
            if ("expected_control_changed_at" not in params
                    or set(params) - self.broker.fields[action] - {"expected_control_changed_at"}
                    or (action == "claim" and not {"request_id", "expected_input_generation"} <= params.keys())
                    or (action == "release" and params.get("smart") is not True)):
                raise RemoteError("invalid_params", "请刷新终端，核对控制权和当前输入。")
            result = await self.broker.control(self.sid, self.controller, action, params)
            return observed_state(result) if isinstance(result, dict) else result
        raise RemoteError("invalid_params", "不支持此编辑器操作。")

    async def respond(self, seq, action, params):
        try:
            value = await self.handle(action, params)
            message = {"seq": seq, "result": public_record(value)}
        except RemoteError as exc:
            message = {"seq": seq, "error": public_record(exc.as_dict())}
        except Exception:
            message = {"seq": seq, "error": {"code": "editor_error", "message": "请查询原记录核对结果。"}}
        if not self.ws.closed:
            await self.ws.send_json({**message, "pairing": self.describe()})

    async def run(self):
        # Independent reads keep the input path responsive. A client must await
        # a receipt before issuing another mutation. Never queue typed input.
        pending = {}
        previous = 0
        try:
            async for frame in self.ws:
                if frame.type != WSMsgType.TEXT:
                    break
                try:
                    data = parse_console_object(frame.data, {"seq", "action", "params"})
                    seq, action, params = data["seq"], data["action"], data.get("params", {})
                    if (type(seq) is not int or not previous < seq < 2**53 or not isinstance(action, str)
                            or not isinstance(params, dict)):
                        break
                except (RemoteError, KeyError):
                    break
                previous = seq
                lane = action if action in {"observe", "status", "input-get"} else "control"
                if lane in pending and not pending[lane].done():
                    await self.ws.send_json({"seq": seq, "error": {"code": "editor_busy",
                                             "message": "请先核对上一条操作。", "details": {"business_input": "not_sent"}}})
                    continue
                pending[lane] = asyncio.create_task(self.respond(seq, action, params))
        finally:
            self.invalidate("closed")
            if "observe" in pending:
                pending["observe"].cancel()
            await asyncio.gather(*pending.values(), return_exceptions=True)

"""Session-scoped browser entry point through a private Web IDE port forward."""
from __future__ import annotations

import asyncio
import re
import secrets
from time import monotonic
from urllib.parse import urlsplit

from aiohttp import web

from .browser_site import start_browser_site
from .dashboard import install_dashboard
from .errors import RemoteError


_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_TOP_LABEL = re.compile(r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
_CREDENTIAL = re.compile(r"[A-Za-z0-9_-]{64}")
_LAUNCH_TTL = 120
_SESSION_TTL = 8 * 60 * 60


def canonical_web_origin(value):
    """Accept a dedicated HTTPS DNS origin, using browser origin serialization."""
    address = None
    if (isinstance(value, str) and len(value) <= 270 and value.startswith("https://")
            and not any(ch in value for ch in "?#@%\\")
            and all(33 <= ord(ch) <= 126 for ch in value)):
        try:
            address = urlsplit(value)
            port = address.port
        except ValueError:
            address = None
    if address is not None and address.path in ("", "/"):
        host = address.hostname or ""
        labels = host.split(".")
        if (len(host) <= 253 and len(labels) > 1 and _TOP_LABEL.fullmatch(labels[-1])
                and all(_LABEL.fullmatch(label) for label in labels)
                and address.netloc.lower() in (host, f"{host}:{port}")
                and (port is None or port > 0)):
            suffix = f":{port}" if port not in (None, 443) else ""
            return f"https://{host}{suffix}"
    raise RemoteError("invalid_web_ide_origin", "请输入 Web IDE 中此端口的独立私有 HTTPS 转发地址。")


def _issue(credentials, lifetime, limit):
    now = monotonic()
    for token, expires in tuple(credentials.items()):
        if expires <= now:
            del credentials[token]
    if len(credentials) >= limit:
        del credentials[next(iter(credentials))]
    token = secrets.token_urlsafe(48)
    credentials[token] = now + lifetime
    return token


class WebConsole:
    def __init__(self, manager, status_provider):
        self._manager = manager
        self._status_provider = status_provider
        self._start_lock = asyncio.Lock()
        self._runner = None
        self._port = None
        self._origin = None
        self._launches = {}
        self._sessions = {}

    async def prepare(self):
        async with self._start_lock:
            if self._runner is None:
                app = web.Application(client_max_size=2 * 1024 * 1024)
                install_dashboard(app, self._manager, None, self._status_provider, web_console=self)
                runner = web.AppRunner(app, access_log=None, shutdown_timeout=5)
                try:
                    await runner.setup()
                    await start_browser_site(runner)
                except BaseException:
                    await runner.cleanup()
                    raise
                self._runner = runner
                self._port = runner.addresses[0][1]
            return {"port": self._port}

    async def close(self):
        if self._runner is not None:
            await self._runner.cleanup()

    def open(self, port, origin):
        if type(port) is not int or port != self._port:
            raise RemoteError("web_ide_port_changed", "请重新执行刚才的控制台命令，转发新提示的端口。")
        origin = canonical_web_origin(origin)
        if origin != self._origin:
            self._launches.clear()
            self._sessions.clear()
            self._origin = origin
        launch = _issue(self._launches, _LAUNCH_TTL, 8)
        return {"url": f"{origin}/ui/#launch={launch}", "scope": "web_ide_console",
                "launch_expires_in": _LAUNCH_TTL}

    def require_origin(self, request):
        hosts = request.headers.getall("Host", ())
        origins = request.headers.getall("Origin", ())
        if (self._origin is None or len(hosts) != 1
                or hosts[0] not in (self._origin.removeprefix("https://"), f"127.0.0.1:{self._port}")
                or (origins and list(origins) != [self._origin])
                or (request.method not in ("GET", "HEAD") and not origins)):
            raise web.HTTPForbidden(text="Web IDE 转发地址不匹配，请使用 rmg ui 输出的链接。")

    def authorized(self, request):
        headers = request.headers.getall("Authorization", ())
        if len(headers) != 1:
            return False
        authorization = headers[0]
        token = authorization.removeprefix("Bearer ")
        return (token != authorization and _CREDENTIAL.fullmatch(token) is not None
                and self._sessions.get(token, 0) > monotonic())

    def redeem(self, launch):
        if (not isinstance(launch, str) or _CREDENTIAL.fullmatch(launch) is None
                or self._launches.pop(launch, 0) <= monotonic()):
            raise web.HTTPUnauthorized(text="打开链接已失效，请从 Web IDE 终端获取新链接。")
        return _issue(self._sessions, _SESSION_TTL, 32)

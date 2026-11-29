"""Shared request validation and response policies for the local console."""
from __future__ import annotations

import inspect
import json
import re

from aiohttp import web

from .errors import RemoteError
from .target_environment import IDENTITY_FIELDS


CONSOLE_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
}
_PRIVATE_KEYS = {
    "token", "ui_token", "control_token", "password", "password_env", "secret", "secrets",
    "private_key", "client_keys", "passphrase", "passphrase_env", "authorization", "data_base64",
    "env", "environment", "credential", "credentials",
}
_PRIVATE_KEY = re.compile(r"token|password|passphrase|secret|authorization|api[_-]?key|private[_-]?key", re.I)


def public_console_value(value):
    """Never deliver control credentials or an alternate raw log encoding to the browser."""
    if isinstance(value, dict):
        return {key: public_console_value(item) for key, item in value.items()
                if key.lower() not in _PRIVATE_KEYS and not _PRIVATE_KEY.search(key)}
    if isinstance(value, (list, tuple)):
        return [public_console_value(item) for item in value]
    return value


def public_target_report(report):
    public = public_console_value(report)
    identity = report.get("environment")
    if isinstance(identity, dict):
        # Only the typed target identity belongs here. Other "environment" objects
        # (for example an operation's environment variables) stay private.
        fields = ("profile", "declared_profile", "protocol", "checked_at", "conflict")
        identity_view = {k: identity[k] for k in fields if k in identity and
                         isinstance(identity[k], (str, float, int, type(None)))}
        conflicts = identity.get("conflicting_fields")
        if isinstance(conflicts, list):
            identity_view["conflicting_fields"] = [key for key in conflicts if key in IDENTITY_FIELDS]
        for key in IDENTITY_FIELDS:
            field = identity.get(key)
            if isinstance(field, dict):
                identity_view[key] = {k: field[k] for k in ("value", "source")
                                      if k in field and isinstance(field[k], (str, type(None)))}
                if type(field.get("observed_at")) in (float, int):
                    identity_view[key]["observed_at"] = field["observed_at"]
                if key == "os_family" and isinstance(field.get("value"), list):
                    identity_view[key]["value"] = [name for name in field["value"] if isinstance(name, str)]
        public["environment"] = identity_view
    return public


def console_result(public_value):
    """Wrap a value already projected for the browser."""
    return web.json_response({"ok": True, "result": public_value})


def public_console_result(value):
    return console_result(public_console_value(value))


async def resolve_value(value):
    return await value if inspect.isawaitable(value) else value


def console_name(value, *, task=False):
    pattern = r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}" if task else r"[\w.-]{1,128}"
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise RemoteError("invalid_name", "A valid task, operation or target identifier is required")
    return value


def console_number(query, name, default, lower, upper):
    value = query.get(name, str(default))
    if not re.fullmatch(r"[0-9]{1,18}", value) or not lower <= int(value) <= upper:
        raise RemoteError("invalid_range", f"{name} must be between {lower} and {upper}")
    return int(value)


async def read_bounded_body(request, *, limit, chunk_size=8192):
    content = bytearray()
    async for chunk in request.content.iter_chunked(chunk_size):
        content.extend(chunk)
        if len(content) > limit:
            raise web.HTTPRequestEntityTooLarge(max_size=limit, actual_size=len(content))
    return content


async def read_console_object(request, allowed, *, limit=262144):
    """Read bounded, unambiguous JSON for console routes with an explicit field set."""
    content = await read_bounded_body(request, limit=limit)

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    def constant(value):
        raise ValueError("non-finite number")

    try:
        body = json.loads(content or b"{}", object_pairs_hook=pairs, parse_constant=constant)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise RemoteError("invalid_params", "A valid JSON object with distinct fields is required") from None
    if not isinstance(body, dict) or set(body) - allowed:
        raise RemoteError("invalid_params", "Unsupported console parameter")
    return body

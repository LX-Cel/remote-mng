"""Display-only caller identities shared by operations and terminal ownership."""
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar

from .errors import RemoteError


REQUEST_SOURCE = ContextVar("remote_mng_request_source", default="cli_or_rpc")
_CALLER = ContextVar("remote_mng_caller", default=None)
_HOST_IDENTITIES = (
    ("claude", "CLAUDE_CODE_SESSION_ID", "Claude Code"),
    ("codex", "CODEX_THREAD_ID", "Codex"),
)


@contextmanager
def caller_scope(identity):
    token = _CALLER.set(identity)
    try:
        yield
    finally:
        _CALLER.reset(token)


def request_actor(source=None, *, controller="agent"):
    if source is not None:
        return session_source(source, controller=controller)
    if isinstance(controller, str) and controller.startswith("developer:"):
        return session_source(controller=controller)
    actor = _CALLER.get()
    if actor is not None:
        return actor
    if REQUEST_SOURCE.get() == "developer_console":
        return session_source({"kind": "console", "name": "控制台"})
    return session_source()


def session_source(source=None, *, controller="agent"):
    if source is None:
        if isinstance(controller, str) and controller.startswith("developer:"):
            return {"kind": "console", "id": controller.removeprefix("developer:"), "name": "控制台"}
        return {"kind": "unknown", "id": None, "name": None}
    if not isinstance(source, dict) or set(source) - {"kind", "id", "name"}:
        raise RemoteError("invalid_session_source", "Session source requires kind, id and an optional name")
    kind, identifier, name = source.get("kind", "agent"), source.get("id"), source.get("name")
    if not isinstance(kind, str) or kind not in {"agent", "cli", "console"}:
        raise RemoteError("invalid_session_source", "Session source kind must be agent, cli or console")
    if identifier is not None and (not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", identifier)):
        raise RemoteError("invalid_session_source", "Client ID must contain 1 to 128 letters, digits, dots, colons, underscores or hyphens")
    if name is not None and (not isinstance(name, str) or not name.strip() or len(name) > 80
                             or any(ord(char) < 32 or ord(char) == 127 for char in name)):
        raise RemoteError("invalid_session_source", "Client name must contain 1 to 80 printable characters")
    if kind == "agent" and not identifier:
        raise RemoteError("invalid_session_source", "An Agent source requires a stable client ID")
    return {"kind": kind, "id": identifier, "name": name.strip() if name else None}


def conversation_id():
    configured = os.environ.get("RMG_CLIENT_ID")
    if configured:
        return configured
    for provider, variable, _ in _HOST_IDENTITIES:
        value = os.environ.get(variable, "")
        if re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", value):
            return provider + "-" + value
    return None


def cli_source(client_id=None, client_name=None, *, interactive=False):
    """A supplied Agent ID stays stable across short-lived CLI invocations."""
    if interactive:
        return session_source({"kind": "cli", "name": "本机终端"})
    identifier = client_id or conversation_id()
    name = client_name or os.environ.get("RMG_CLIENT_NAME")
    if not name and identifier:
        name = next((label for provider, variable, label in _HOST_IDENTITIES
                     if (value := os.environ.get(variable)) and identifier == provider + "-" + value), None)
    if name and not identifier:
        raise RemoteError("invalid_session_source", "Use --client-id or RMG_CLIENT_ID with an Agent name")
    return session_source({"kind": "agent" if identifier else "cli", "id": identifier, "name": name})

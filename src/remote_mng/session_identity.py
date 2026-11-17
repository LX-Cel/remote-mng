"""Display-only caller identities for shared terminal ownership."""
import os
import re

from .errors import RemoteError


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


def cli_source(client_id=None, client_name=None, *, interactive=False):
    """A supplied Agent ID stays stable across short-lived CLI invocations."""
    if interactive:
        return session_source({"kind": "cli", "name": "本机终端"})
    identifier = client_id or os.environ.get("RMG_CLIENT_ID")
    name = client_name or os.environ.get("RMG_CLIENT_NAME")
    if name and not identifier:
        raise RemoteError("invalid_session_source", "Use --client-id or RMG_CLIENT_ID with an Agent name")
    return session_source({"kind": "agent" if identifier else "cli", "id": identifier, "name": name})

"""Validate named distribution metadata without importing a manager or loading extension packages."""
from __future__ import annotations

import base64
import re
from urllib.parse import unquote, urlsplit

from ..errors import RemoteError
from ..extensions.protocol import API_VERSION, DIGEST, EVENTS, ID, PERMISSIONS, RESERVED, VERSION


MAX_EXTENSIONS = 64
VSCODE_API = 1


def invalid(message):
    return RemoteError("invalid_distribution", message)


def directory_path(source):
    """Canonical local path for a target, independent of the host building the Skill."""
    path = unquote(urlsplit(source).path, errors="strict")
    if (not path.isprintable() or not path.startswith("/") or path.startswith("//")
            or "\\" in path or ".." in path.split("/")):
        raise invalid("Use an absolute, local directory URI")
    return path[1:] if re.match(r"^/[a-zA-Z]:/", path) else path


def source_type(source):
    if source == "offline":
        return "offline"
    if not isinstance(source, str) or len(source) > 2048 or not source.isprintable():
        raise invalid("Use offline, github:owner/repo, an HTTPS base URL or an absolute file URI")
    if re.fullmatch(r"github:[a-zA-Z0-9_-]+/[a-zA-Z0-9_][a-zA-Z0-9_.-]*", source):
        return "github"
    try:
        parsed = urlsplit(source)
        if (parsed.query or parsed.fragment or parsed.username is not None or parsed.password is not None
                or "\\" in source or not parsed.path.startswith("/") and not parsed.hostname):
            raise ValueError
        if parsed.scheme == "file" and not parsed.netloc:
            directory_path(source)
            return "directory"
        if (parsed.hostname and not any(c.isspace() for c in source)
                and (parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "::1")))):
            if parsed.port is not None and not 1 <= parsed.port <= 65535:
                raise ValueError
            return "static"
    except (ValueError, OSError):
        pass
    raise invalid("Use an absolute file URI, github:owner/repo or credential-free HTTPS base URL")


def valid_publisher(value):
    try:
        raw = base64.b64decode(value, validate=True)
        return len(raw) == 32 and base64.b64encode(raw).decode("ascii") == value
    except (TypeError, ValueError):
        return False


def _identifier(value):
    return isinstance(value, str) and ID.fullmatch(value) and not RESERVED.fullmatch(value)


def _packages(rows):
    if not isinstance(rows, list) or len(rows) > MAX_EXTENSIONS:
        raise ValueError
    allowed = PERMISSIONS | {"event." + event for event in EVENTS}
    ids, packages = set(), {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"id", "version", "permissions", "sha256"}:
            raise ValueError
        key, permissions, digest = row["id"], row["permissions"], row["sha256"]
        if (not _identifier(key) or key in ids or not VERSION.fullmatch(row["version"])
                or not DIGEST.fullmatch(digest) or digest in packages.values()
                or not isinstance(permissions, list) or permissions != sorted(set(permissions))
                or not set(permissions) <= allowed):
            raise ValueError
        ids.add(key)
        packages[f"extensions/packages/{digest}.rmgx"] = digest
    return packages


def core_version(manifest, fallback):
    """Select protocol features from a checked core, independent of publisher numbering."""
    profile = manifest.get("distribution")
    return profile["core"]["version"] if profile else fallback


def profile_of(manifest):
    """Cross-check the executable's identity and every bundled package against its inventory."""
    try:
        packages = {name: digest for name, digest in manifest.get("files", {}).items()
                    if name.casefold().startswith("extensions/")}
        if "distribution" not in manifest and not packages:
            return None
        info = manifest["distribution"]
        if (not isinstance(info, dict) or type(info["format"]) is not int or info["format"] != 1
                or type(info["apiVersion"]) is not int or info["apiVersion"] != API_VERSION
                or type(manifest["extension_api"]) is not int or manifest["extension_api"] != API_VERSION
                or not _identifier(info["id"]) or info["id"] == "remote-mng"
                or not isinstance(info["name"], str) or not info["name"].strip()
                or len(info["name"]) > 96 or not info["name"].isprintable()
                or info["channel"] not in ("stable", "preview")
                or info["version"] != manifest["version"] or not VERSION.fullmatch(info["version"])
                or not VERSION.fullmatch(info["core"]["version"])
                or not re.fullmatch("[a-f0-9]{40}", info["core"]["revision"])
                or info["core"]["revision"] != manifest["revision"]
                or ("lock_sha256" in info and not DIGEST.fullmatch(info["lock_sha256"]))
                or not valid_publisher(info["publicKey"]) or _packages(info["extensions"]) != packages):
            raise ValueError
        source_type(info["source"])
        return info
    except (RemoteError, KeyError, TypeError, ValueError, AttributeError):
        raise invalid("Invalid distribution identity") from None

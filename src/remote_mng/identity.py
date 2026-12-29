"""Release identity is read only next to a frozen executable, never from a workspace."""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys

from .errors import RemoteError


def profile_of(manifest):
    info = manifest.get("distribution")
    if info is None:
        return None
    try:
        if (not isinstance(info, dict) or info["format"] != 1 or info["apiVersion"] != 1
                or info["id"] == "remote-mng"
                or info["version"] != manifest["version"]
                or not re.fullmatch("[a-z][a-z0-9-]{0,47}", info["id"])
                or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", info["version"])
                or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", info["core"]["version"])
                or not re.fullmatch("[a-f0-9]{40}", info["core"]["revision"])
                or not isinstance(info["source"], str) or not isinstance(info["publicKey"], str)
                or not isinstance(info["extensions"], list)):
            raise ValueError
    except (KeyError, ValueError, TypeError):
        raise RemoteError("invalid_distribution", "Invalid distribution identity") from None
    return info


def selected():
    if not getattr(sys, "frozen", False):
        return None
    path = Path(sys.executable).parent / "rmg-release.json"
    if not path.is_file():
        return None
    try:
        if path.stat().st_size > 8 * 1024 * 1024:
            raise ValueError
        metadata = json.loads(path.read_text(encoding="utf-8"))
        return profile_of(metadata)
    except (ValueError, OSError, AttributeError):
        raise RemoteError("invalid_distribution", "The release metadata does not match this runtime") from None


def ensure_same(before, after):
    if before is None and after is None:
        return
    if before and after and all(before[k] == after[k] for k in ("id", "source", "publicKey")):
        return
    raise RemoteError("distribution_mismatch", "Use a separate installation for a different release source or identity")


def describe(info):
    return {k: info[k] for k in ("id", "name", "version", "apiVersion", "core", "extensions")} if info else None


def stamp(profile):
    if not profile:
        return ""
    import hashlib
    payload = [profile[field] for field in ("id", "publicKey", "source")]
    return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()


def check_home(home, profile, *, claim=False):
    """Never adopt a different installation's state, even if the versions happen to match."""
    marker = home / ".rmg-distribution"

    def refuse():
        raise RemoteError("distribution_mismatch", "Choose a separate state directory for this distribution")

    def read():
        try:
            if (marker.is_symlink() or not profile or marker.stat().st_size > 128
                    or json.loads(marker.read_text("ascii")) != stamp(profile)):
                refuse()
        except (OSError, ValueError):
            refuse()

    if marker.exists() or marker.is_symlink():
        read()
        return
    if not profile:
        return
    if any((home / item).exists() for item in ("config.json", "state.sqlite3", "runtime/server.json",
                                               "credentials/vault.json", "extensions/active.json")):
        refuse()
    if claim:
        from filelock import FileLock
        from .install_files import safe_install_path, write_install_json
        safe_install_path(marker)
        with FileLock(home / ".rmg-distribution.lock", timeout=5):
            if not marker.exists():
                write_install_json(marker, stamp(profile))
            read()


DISTRIBUTION = selected()
DISTRIBUTION_STAMP = stamp(DISTRIBUTION)
SUFFIX = "-" + DISTRIBUTION["id"] if DISTRIBUTION else ""
INSTALL_NAME = "remote-mng" + SUFFIX
COMMAND_NAME = "rmg" + SUFFIX

"""Keep local SSH pins attached to the reviewed route, not to a form draft."""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path


def match_host_keys(records, host, address, port):
    """Use AsyncSSH's allow-list matching and retain *all* applicable revocations.

    Port fallback in the pinned version may replace a result containing only
    revocations. Conversely, a trusted port entry can mask a global revocation.
    Match both scopes for deny entries only, including a resolved peer address.
    """
    port = port or 22
    bare = records.match(host, address, None)
    selected = list(records.match(host, address, port) if port != 22 else bare)
    denied = [bare] if port != 22 else []
    for endpoint in {host, address} - {""}:
        denied.append(records.match(f"[{endpoint}]:{port}", "", None))
    # The public known_hosts callback returns seven lists in this order.
    revoked_keys, revoked_certs, revoked_subjects = 2, 4, 6
    for index in (revoked_keys, revoked_certs, revoked_subjects):
        selected[index] = list(selected[index])
        for match in denied:
            selected[index].extend(value for value in match[index] if value not in selected[index])
    return tuple(selected)


def _managed_source(home, path):
    if path and Path(path).parent == home / "known-hosts":
        matched = re.fullmatch(r"([0-9a-f]{24})-[0-9a-f]{16}\.known_hosts", Path(path).name)
        if matched:
            return matched.group(1)
    return None


def _source_id(name, route, host, port, path):
    # Keep the original trust source distinguishable even after a key rotation.
    fields = [name, route, host, port, os.path.normcase(str(Path(path).expanduser()))]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()[:24]


def managed_key_path(home, name, route, host, port, key, previous, source):
    """Snapshot deny rules verbatim without importing other trust entries.

    Keep the original patterns. A direct connection may resolve a different
    peer later. Re-scoping or filtering by today's peer can remove a denial.
    """
    denied = "".join(line + "\n" for line in source.decode().splitlines()
                     if re.match(r"^\s*@\s*revoked\s", line))
    endpoint = _managed_source(home, previous) or _source_id(name, route, host, port, previous)
    digest = hashlib.sha256((key + denied).encode()).hexdigest()[:16]
    return home / "known-hosts" / f"{endpoint}-{digest}.known_hosts", denied


def _route(config):
    """Ignore login secrets and presentation settings, never the route to a host."""
    proxy = config.get("proxy") or {}
    return (config.get("protocol", "ssh"), config.get("host"), config.get("port"),
            config.get("username"), config.get("ssh_config"), config.get("transport"),
            tuple(proxy.get(field) for field in ("type", "host", "port", "username_ref", "username_env")),
            _route(config["jump"]) if config.get("jump") else None)


def same_connection(saved, requested, *, home, name):
    """Recognize an existing profile, without importing its credentials into a new one."""
    if _route(saved) != _route(requested):
        return False
    if any(saved.get(key) != requested.get(key) for key in ("login_flow", "login_steps")):
        return False
    for route, source, candidate in (("target", saved, requested),
                                     ("jump", saved.get("jump") or {}, requested.get("jump") or {})):
        path = candidate.get("known_hosts")
        if path and source.get("known_hosts") != path:
            if _managed_source(home, source.get("known_hosts")) != _source_id(
                    name, route, candidate["host"], candidate.get("port", 22), path):
                return False
        if source.get("client_keys") != candidate.get("client_keys"):
            return False
    return True


def retain_host_keys(home: Path, before: dict | None, after: dict, *, retain_missing=True):
    """Reconcile only manager-created references in a validated, same-name replacement.

    No search by IP, alias, or file glob. A new generation never inherits a stale
    reference carried by an editor. An explicit patch may remove even a managed pin.
    """
    if not before:
        return

    def reconcile(old, new, same_parent):
        same = same_parent and _route(old) == _route(new)
        pin = old.get("known_hosts")
        if _managed_source(home, pin):
            if same and retain_missing and "known_hosts" not in new:
                new["known_hosts"] = pin
            elif not same and new.get("known_hosts") == pin:
                new.pop("known_hosts")
        for field in ("jump", "transfer"):
            if old.get(field) and new.get(field):
                reconcile(old[field], new[field], same if field == "transfer" else same_parent)

    reconcile(before, after, True)

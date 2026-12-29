"""Offline publication checks. Never execute the archives, editor, Skill or installers."""
import base64
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from ..distribution import _digest
from ..errors import RemoteError
from ..extensions.contract import decode
from ..install_files import safe_install_path
from ..release_assets import (
    offline_installer_name, project_skill_archive_name, standalone_archive_name, vscode_extension_name,
)
from .project import profile_from
from .source import MAX_INDEX, authenticate, index_name, installer_record


def _check(condition):
    if not condition:
        raise ValueError


def _file(folder, name, limit):
    path = folder / name
    safe_install_path(path)
    _check(path.is_file() and 0 < path.stat().st_size <= limit)
    return path


def _signed(folder, name, key):
    payload = _file(folder, name, MAX_INDEX).read_bytes()
    key.verify(_file(folder, name + ".sig", 64).read_bytes(), payload)
    return payload


def _asset(folder, name, key):
    path = _file(folder, name, 2 * 1024**3)
    digest = _digest(path)
    _check(_signed(folder, name + ".sha256", key) == f"{digest}  {name}\n".encode("ascii"))
    return {"asset": name, "bytes": path.stat().st_size, "sha256": digest}


def _inspect(folder, saved, require_installers):
    profile = profile_from(saved)
    version = saved["version"]
    key = Ed25519PublicKey.from_public_bytes(base64.b64decode(profile["publicKey"], validate=True))
    raw = _file(folder, index_name(saved, version), MAX_INDEX).read_bytes()
    _check(_file(folder, index_name(saved, channel=saved["channel"]), MAX_INDEX).read_bytes() == raw)
    release = authenticate(decode(raw), profile)
    _check(all(release[k] == value for k, value in profile.items()))
    _check(set(release["artifacts"]) == set(saved["archives"]))
    _check(("vscode" in saved) == ("vscode" in release))
    assets, installers = {}, []
    for platform in saved["archives"]:
        name = standalone_archive_name(version, platform)
        assets[name] = _asset(folder, name, key)
        _check(assets[name] == release["artifacts"][platform])
        installer = offline_installer_name(version, platform)
        if require_installers or any((folder / (installer + suffix)).exists() for suffix in ("", ".sha256", ".sha256.sig", ".json")):
            assets[installer] = _asset(folder, installer, key)
            record = decode(_file(folder, installer + ".json", MAX_INDEX).read_bytes())
            _check(authenticate(record, profile) == installer_record(profile, raw, platform, assets[installer]))
            installers.append(platform)
    if "vscode" in saved:
        name = vscode_extension_name(version, distribution=saved["id"])
        assets[name] = _asset(folder, name, key)
        _check(assets[name] == release["vscode"])
    skill = project_skill_archive_name(version)
    assets[skill] = _asset(folder, skill, key)
    _check(assets[skill] == release["skill"])
    record = _signed(folder, version + ".json", key)
    _check(decode(record) == {"version": version, "size": assets[skill]["bytes"], "sha256": assets[skill]["sha256"]})
    if saved["channel"] == "stable":
        _check(_signed(folder, "latest.json", key) == record)
    return {"state": "verified", **profile, "assets": assets, "installers": sorted(installers)}


def verify_assets(folder, saved, *, require_installers=False):
    try:
        return _inspect(Path(folder).absolute(), saved, require_installers)
    except (InvalidSignature, KeyError, TypeError, ValueError, OSError, RemoteError):
        raise RemoteError("distribution_integrity",
                          "Release assets are missing or do not match the pinned version and publisher") from None

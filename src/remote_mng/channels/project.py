"""Resolve local inputs without importing packages, running hooks or contacting any upstream."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import zipfile

from filelock import FileLock

from ..distribution import MANIFEST, _digest, _relative
from ..errors import RemoteError
from ..extensions import API_VERSION
from ..extensions.contract import DIGEST, MAX_MESSAGE, VERSION, decode, document, encode, keys, label, valid_id
from ..extensions.packages import Package, atomic_bytes, safe_file, sha
from ..runtime import CONTRACTS
from .metadata import MAX_EXTENSIONS, invalid, source_type, valid_publisher
from .source import key_for, public_key

CONFIG = "distribution.yaml"
LOCK = "distribution.lock"


def pretty(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def check(condition, message):
    if not condition:
        raise invalid(message)


def init(project, home, *, identifier=None, name=None, source="offline", signing_key=None):
    folder = Path(project).resolve()
    key = valid_id(identifier or folder.name)
    check(key != "remote-mng", "Choose an ID distinct from the standalone runtime")
    source_type(source)
    check(not (folder / CONFIG).exists() and not (folder / LOCK).exists(), "Choose a new distribution directory")
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    key_path = Path(signing_key) if signing_key else Path(home) / "signing" / (key + ".key")
    check(not key_path.resolve().is_relative_to(folder), "Keep the signing key outside the distribution repository")
    private = key_for(home, key, signing_key, create=True)
    config = {"id": key, "name": label(name or "remote-mng " + key), "version": "1.0.0",
              "apiVersion": API_VERSION, "source": source, "publicKey": public_key(private),
              "core": [], "extensions": [], "channel": "stable"}
    with (folder / CONFIG).open("xb") as out:
        out.write(pretty(config))
    if not (folder / ".gitignore").exists():
        with (folder / ".gitignore").open("xb") as out:
            out.write(b"/dist/\n/.distribution.lock\n*.key\n")
    return config


def configured(project):
    return _validate_config(document(safe_file(project, CONFIG, MAX_MESSAGE)))


def _validate_config(config):
    required = {"id", "name", "version", "apiVersion", "source", "publicKey", "core", "extensions", "channel"}
    keys(config, required | {"vscode"}, required)
    if "vscode" in config:
        check(isinstance(config["vscode"], str) and config["vscode"].strip(),
              "Supply a VSIX path or remove the vscode key")
    valid_id(config["id"])
    check(config["id"] != "remote-mng", "Choose an ID distinct from the standalone runtime")
    label(config["name"])
    source_type(config["source"])
    check(isinstance(config["version"], str) and VERSION.fullmatch(config["version"]), "Use version x.y.z")
    check(config["channel"] in ("stable", "preview"), "Use the stable or preview channel")
    check(type(config["apiVersion"]) is int and config["apiVersion"] == API_VERSION,
          "The distribution requires a different extension API")
    check(isinstance(config["core"], list) and len(config["core"]) <= 4
          and isinstance(config["extensions"], list) and len(config["extensions"]) <= MAX_EXTENSIONS
          and valid_publisher(config["publicKey"]), "Invalid distribution inputs")
    return config


def reference(root, file):
    try:
        return Path(os.path.relpath(Path(file).resolve(), root)).as_posix()
    except ValueError:
        raise invalid("Stage inputs on the same volume as the distribution") from None


def local(root, ref):
    check(isinstance(ref, str) and ref and not Path(ref).is_absolute()
          and not re.search(r"[:\\\x00]", ref), "Use a portable relative input path")
    path = root / ref
    check(path.is_file() and not path.is_symlink() and path.stat().st_size <= 2 * 1024**3,
          "One build input is missing or not a regular file")
    return path


def validated_archive(path):
    """Cross-platform, non-executing manifest check for an upstream core."""
    import hashlib
    import stat
    try:
        with zipfile.ZipFile(path) as source:
            info = source.infolist()
            check(0 < len(info) <= 30000 and sum(i.file_size for i in info) <= 2 * 1024**3,
                  "Core archive exceeds the release limits")
            check(source.getinfo(MANIFEST).file_size <= 8 * 1024 * 1024, "Release manifest too large")
            meta = json.loads(source.read(MANIFEST))
            check(meta.get("format") == 1 and meta.get("product") == "remote-mng" and "distribution" not in meta,
                  "Choose an unmodified standalone upstream archive")
            if (meta.get("contracts") != CONTRACTS or type(meta.get("extension_api")) is not int
                    or meta["extension_api"] != API_VERSION):
                raise RemoteError("extension_incompatible", "The upstream runtime does not support these contracts")
            check(VERSION.fullmatch(meta["version"]) and re.fullmatch("[a-f0-9]{40}", meta["revision"]),
                  "Choose a core with a fixed version and source revision")
            check(re.fullmatch("(windows|linux)-(x86_64|arm64)", meta["platform"]), "Unknown platform")
            exe = "rmg.exe" if meta["platform"].startswith("windows") else "rmg"
            check(meta.get("executable") == exe and exe in meta["files"], "Missing the standalone runtime")
            check(len({row.filename.casefold() for row in info}) == len(info)
                  and {row.filename for row in info} == set(meta["files"]) | {MANIFEST},
                  "The upstream inventory and archive must match")
            for row in info:
                _relative(row.filename)
                check(stat.S_IFMT(row.external_attr >> 16) in (0, stat.S_IFREG)
                      and not row.is_dir() and row.orig_filename == row.filename
                      and not row.filename.casefold().startswith("extensions/"), "Unexpected file in the core archive")
                if row.filename == MANIFEST:
                    continue
                with source.open(row) as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                if digest != meta["files"][row.filename]:
                    raise RemoteError("distribution_integrity", "An upstream file does not match its inventory")
            return meta
    except (zipfile.BadZipFile, OSError, KeyError, ValueError, TypeError, AttributeError, RuntimeError):
        raise invalid("Invalid upstream archive") from None


def pin(root, config):
    check(config["core"], "Select a standalone core archive with --core")
    result = {k: config[k] for k in ("id", "name", "version", "apiVersion", "channel", "source", "publicKey")}
    result.update(format=1, config_sha256=sha(encode(config)), extensions=[])
    archives = {}
    editor_apis = []
    for ref in config["core"]:
        path = local(root, ref)
        meta = validated_archive(path)
        editor_apis.append(meta.get("vscode_api"))
        current = {key: meta[key] for key in ("version", "revision")}
        check(result.setdefault("core", current) == current, "All platforms must use one core revision")
        platform = meta["platform"]
        check(platform not in archives, "Choose only one core per platform")
        archives[platform] = {"sha256": _digest(path), "bytes": path.stat().st_size}
    result["archives"] = archives
    ids = set()
    for ref in config["extensions"]:
        package = Package.from_path(local(root, ref))
        key = package.spec["id"]
        check(key not in ids, "Each extension ID must be unique")
        ids.add(key)
        result["extensions"].append({"id": key, "version": package.spec["version"],
                                     "permissions": package.permissions, "sha256": package.digest})
    if "vscode" in config:
        from .companions import verify_vsix
        path = local(root, config["vscode"])
        verify_vsix(path, result["core"], editor_apis)
        result["vscode"] = {"sha256": _digest(path), "bytes": path.stat().st_size}
    return result


def profile_from(saved):
    profile = {k: saved[k] for k in ("format", "id", "name", "version", "apiVersion", "channel",
                                     "source", "publicKey", "core", "extensions")}
    # Includes original core/VSIX digests, never local paths or signing material.
    return {**profile, "lock_sha256": sha(encode(saved))}


def _saved(root):
    try:
        data = decode(safe_file(root, LOCK, MAX_MESSAGE))
        if (data["format"] != 1 or not VERSION.fullmatch(data["version"])
                or not isinstance(data["archives"], dict) or not isinstance(data["extensions"], list)
                or not DIGEST.fullmatch(data["config_sha256"])):
            raise ValueError
        pins = [*data["archives"].values(), *data["extensions"]]
        if "vscode" in data:
            pins.append(data["vscode"])
        if not all(DIGEST.fullmatch(item["sha256"]) for item in pins):
            raise ValueError
        if len({valid_id(item["id"]) for item in data["extensions"]}) != len(data["extensions"]):
            raise ValueError
        return data
    except (RemoteError, KeyError, ValueError, TypeError):
        raise RemoteError("distribution_integrity", "Missing or invalid distribution.lock") from None


def _merge_extensions(root, config, prior, changes, removals):
    # Use the reviewed IDs even when an old build artifact is no longer on disk.
    if prior:
        if prior["config_sha256"] != sha(encode(config)) or len(prior["extensions"]) != len(config["extensions"]):
            raise RemoteError("distribution_integrity", "Lock manual configuration edits before syncing assets")
        existing = {row["id"]: ref for row, ref in zip(prior["extensions"], config["extensions"], strict=True)}
    else:
        existing = {Package.from_path(local(root, ref)).spec["id"]: ref for ref in config["extensions"]}
    selected = set()
    for name in removals or []:
        check(valid_id(name) in existing, "Only an existing extension can be removed")
        del existing[name]
        selected.add(name)
    for file in changes or []:
        ref = reference(root, file)
        name = Package.from_path(local(root, ref)).spec["id"]
        check(name not in selected, "Specify one change per extension ID")
        existing[name] = ref
        selected.add(name)
    config["extensions"] = list(existing.values())
    return selected


def _unchanged(prior, resolved, core, selected, vscode):
    if not core and prior["archives"] != resolved["archives"]:
        raise RemoteError("distribution_integrity", "Unselected core archives changed")
    if not prior["archives"].keys() <= resolved["archives"].keys():
        raise RemoteError("distribution_integrity", "Supply all previously supported platforms when updating the core")
    if not vscode and prior.get("vscode") != resolved.get("vscode"):
        raise RemoteError("distribution_integrity", "Unselected VSIX changed")
    before = {row["id"]: row for row in prior["extensions"] if row["id"] not in selected}
    after = {row["id"]: row for row in resolved["extensions"] if row["id"] not in selected}
    if before != after:
        raise RemoteError("distribution_integrity", "Unselected extension inputs changed")


def sync(project, *, core=None, extensions=None, remove=None, vscode=None, version=None, refresh=False):
    root = Path(project).resolve()
    with FileLock(root / ".distribution.lock", timeout=5):
        config = configured(root)
        prior = _saved(root) if (root / LOCK).exists() else None
        selected = set()
        if not refresh:
            selected = _merge_extensions(root, config, prior, extensions, remove)
        if core is not None:
            config["core"] = [reference(root, item) for item in core]
        if vscode is not None:
            config["vscode"] = reference(root, vscode)
        if version is not None:
            check(VERSION.fullmatch(version), "Use version x.y.z")
            config["version"] = version
        resolved = pin(root, _validate_config(config))
        if prior:
            if not refresh:
                _unchanged(prior, resolved, core, selected, vscode)
            check(all(prior.get(k) == resolved[k] for k in ("id", "source", "publicKey")),
                  "A different identity or source needs a separate distribution")
            if prior != resolved:
                check(tuple(map(int, prior["version"].split("."))) < tuple(map(int, config["version"].split("."))),
                      "Increment the distribution version before changing pinned inputs")
        # Both serialized documents must be readable by the next sync before either is published.
        settings, pins = pretty(config), pretty(resolved)
        check(max(len(settings), len(pins)) <= MAX_MESSAGE, "Distribution documents exceed the size limit")
        before = (root / CONFIG).read_bytes()
        changed = any(item is not None for item in (core, extensions, remove, vscode, version))
        if changed:
            atomic_bytes(root / CONFIG, settings)
        try:
            atomic_bytes(root / LOCK, pins)
        except OSError:
            if changed:
                atomic_bytes(root / CONFIG, before)
            raise
        return resolved


def locked(root):
    config = configured(root)
    saved = _saved(root)
    if saved.get("config_sha256") != sha(encode(config)):
        raise RemoteError("distribution_integrity", "Review and lock the changed distribution configuration")
    expected = [*config["core"], *config["extensions"]]
    known = [*saved["archives"].values(), *saved["extensions"]]
    if ("vscode" in config) != ("vscode" in saved):
        raise RemoteError("distribution_integrity", "The editor pin and configuration differ")
    if "vscode" in config:
        expected.append(config["vscode"])
        known.append(saved["vscode"])
    # Reject stale bytes before reading an archive member or executing a build tool.
    known_hashes = sorted(entry["sha256"] for entry in known)
    if sorted(_digest(local(root, ref)) for ref in expected) != known_hashes:
        raise RemoteError("distribution_integrity", "A pinned input changed. Review the release before syncing.")
    if pin(root, config) != saved:
        raise RemoteError("distribution_integrity", "The distribution lock does not match the reviewed inputs")
    return config, saved

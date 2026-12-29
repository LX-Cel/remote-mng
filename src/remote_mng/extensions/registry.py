"""An atomic, home-scoped index of explicitly approved extension versions."""
from __future__ import annotations

from copy import deepcopy
from functools import lru_cache

from filelock import FileLock
from pathlib import Path
import sys

from ..identity import DISTRIBUTION
from ..install_files import safe_install_path
from ..errors import RemoteError
from .contract import DIGEST, EVENTS, PERMISSIONS, arguments, decode, encode, names, require, valid_id
from .packages import Description, Package, atomic_bytes, safe_file


@lru_cache(maxsize=32)
def _description(root, name, digest, revision):
    # Cache only the reviewed contract, never executable bytes, grants or settings.
    package = Package.read(safe_file(root, name), digest)
    return Description(package.spec, digest)


def _metadata(root, name, digest):
    try:
        s = (root / name).stat(follow_symlinks=False)
    except OSError:
        raise RemoteError("invalid_extension", "Cannot read the installed package") from None
    revision = (s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_ctime_ns, s.st_mtime_ns)
    return deepcopy(_description(root, name, digest, revision))


class Registry:
    def __init__(self, home):
        self.home = Path(home)
        self.root = self.home / "extensions"
        self.index = self.root / "active.json"

    def entries(self):
        entries = self._local()
        if DISTRIBUTION:
            for ref in DISTRIBUTION["extensions"]:
                key = valid_id(ref["id"])
                local = entries.get(key, {})
                active = {"sha256": ref["sha256"], "permissions": ref["permissions"]}
                settings = (local["active"].get("settings") if local.get("bundled")
                            else local.get("bundled_settings"))
                if settings:
                    active["settings"] = settings
                entries[key] = {"active": active, "enabled": local.get("enabled", True), "bundled": True}
        return {k: v for k, v in entries.items() if not v.get("bundled") or
                DISTRIBUTION and any(row["id"] == k for row in DISTRIBUTION["extensions"])}

    def _local(self):
        safe_install_path(self.index)
        if not self.index.exists():
            return {}
        data = decode(safe_file(self.root, self.index.name))
        require(isinstance(data, dict) and data.get("schema") == 1 and isinstance(data.get("entries"), dict),
                "Invalid extension registry")
        entries = data["entries"]
        for key, entry in entries.items():
            valid_id(key)
            require(isinstance(entry, dict) and type(entry.get("enabled")) is bool
                    and isinstance(entry.get("active"), dict) and type(entry.get("bundled", False)) is bool
                    and isinstance(entry.get("bundled_settings", {}), dict))
            for version in (entry.get("active"), entry.get("previous")):
                if version is None:
                    continue
                require(isinstance(version, dict) and isinstance(version.get("sha256"), str)
                        and DIGEST.fullmatch(version["sha256"]))
                names(version.get("permissions"), PERMISSIONS | {"event." + key for key in EVENTS})
        return entries

    def _save(self, entries):
        local = self._local()
        for key, entry in entries.items():
            if entry.get("bundled"):
                if not local.get(key, {}).get("bundled") and key in local:
                    # Keep the local package and its configuration intact when a release
                    # adds the same ID. A disable must also survive a program rollback.
                    local[key]["enabled"] = entry["enabled"]
                    local[key]["bundled_settings"] = entry["active"].get("settings", {})
                    continue
                active = {"sha256": entry["active"]["sha256"], "permissions": entry["active"]["permissions"]}
                if "settings" in entry["active"]:
                    active["settings"] = entry["active"]["settings"]
                local[key] = {"enabled": entry["enabled"], "active": active, "bundled": True}
            else:
                local[key] = entry
        atomic_bytes(self.index, encode({"schema": 1, "entries": local}))

    def package(self, key, version, *, metadata_only=False):
        require(isinstance(version, dict), "Extension has no installed version")
        digest = version["sha256"]
        require(isinstance(digest, str) and DIGEST.fullmatch(digest))
        bundled = DISTRIBUTION and next((ref for ref in DISTRIBUTION["extensions"] if ref["id"] == key), None)
        root = Path(sys.executable).parent / "extensions" if bundled else self.root
        name = f"packages/{digest}.rmgx"
        package = (_metadata(root, name, digest) if metadata_only else
                   Package.read(safe_file(root, name), digest))
        if bundled:
            require(bundled["sha256"] == digest and bundled["version"] == package.spec["version"],
                    "Package does not match the installed release")
        require(key == package.spec["id"] and package.permissions == version["permissions"],
                "Reinstall the extension with the reviewed permissions")
        return package

    def lock(self):
        safe_install_path(self.root / "active.lock")
        self.root.mkdir(exist_ok=True, parents=True, mode=0o700)
        return FileLock(self.root / "active.lock", timeout=5)

    def install(self, path, digest, permissions):
        data = safe_file(Path(path).resolve().parent, Path(path).resolve().name)
        package = Package.read(data, digest)
        if sorted(permissions) != package.permissions:
            raise RemoteError("extension_permission", "Grant exactly the permissions you reviewed",
                              {"required": package.permissions})
        key = package.spec["id"]
        with self.lock():
            entries = self.entries()
            old = entries.get(key, {})
            if old.get("bundled"):
                raise RemoteError("distribution_managed", "This extension follows its distribution version")
            if not old:
                retired = self._local().get(key)
                if retired and retired.get("bundled"):
                    # A release may temporarily drop a built-in. Don't transfer its settings
                    # to standalone code, or forget a local disable when it comes back.
                    old = {"enabled": retired["enabled"],
                           "bundled_settings": retired["active"].get("settings", {})}
            active = {"sha256": digest, "permissions": package.permissions}
            if settings := old.get("active", {}).get("settings"):
                arguments(settings, package.spec.get("settings", {"type": "object"}))
                active["settings"] = settings
            destination = self.root / f"packages/{digest}.rmgx"
            safe_install_path(destination)
            atomic_bytes(destination, data)
            if old.get("active") != active:
                entries[key] = {**old, "enabled": old.get("enabled", True), "active": active,
                                "previous": old.get("active")}
                self._save(entries)
            return {**package.describe(), "enabled": entries[key]["enabled"]}

    def configure(self, key, settings):
        with self.lock():
            entries = self.entries()
            if valid_id(key) not in entries:
                raise RemoteError("extension_missing", "Extension is not installed")
            active = entries[key]["active"]
            package = self.package(key, active)
            arguments(settings, package.spec.get("settings", {"type": "object"}))
            if settings:
                active["settings"] = settings
            else:
                active.pop("settings", None)
            self._save(entries)
            return {"id": key, "sha256": active["sha256"], "configured": sorted(settings)}

    def change(self, key, action):
        with self.lock():
            entries = self.entries()
            if valid_id(key) not in entries:
                raise RemoteError("extension_missing", "Extension is not installed")
            entry = entries[key]
            if action == "rollback":
                if entry.get("bundled"):
                    raise RemoteError("distribution_managed", "Roll back this distribution as a unit")
                if not entry.get("previous"):
                    raise RemoteError("extension_no_rollback", "No earlier approved package is available")
                entry["active"], entry["previous"] = entry["previous"], entry["active"]
            elif action in ("enable", "disable"):
                entry["enabled"] = action == "enable"
            else:
                raise RemoteError("invalid_extension", "Unknown extension action")
            if action == "disable":
                result = {"id": key, "sha256": entry["active"]["sha256"]}
            else:
                result = self.package(key, entry["active"]).describe()
            self._save(entries)
            return {**result, "enabled": entry["enabled"]}

"""User-scoped configuration; authentication is referenced, never embedded."""
from __future__ import annotations

import json
import hashlib
import os
import re
import uuid
from pathlib import Path
from typing import Literal

from filelock import FileLock
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .connection_routes import validate_login
from .credentials import valid_reference
from .errors import RemoteError
from .host_identity import retain_host_keys
from .store import open_readonly_database
from .runtime import management_home
from .runtime import home_path as home_path
from .ssh_onboarding import endpoint_port


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid")
    protocol: Literal["ssh", "telnet"] = "ssh"
    host: str = Field(min_length=1)
    port: int | None = Field(default=None, ge=1, le=65535)
    username: str | None = None
    password_env: str | None = None
    passphrase_env: str | None = None
    password_ref: str | None = None
    passphrase_ref: str | None = None
    client_keys: list[str] | None = None
    known_hosts: str | None = None
    ssh_config: list[str] | None = None
    connect_timeout: float = Field(default=15, gt=0, le=300)
    encoding: str = "utf-8"
    term_type: str = "xterm"
    shell: Literal["posix", "auto", "unknown"] | None = None
    cols: int = Field(default=80, ge=1, le=1000)
    rows: int = Field(default=24, ge=1, le=1000)
    transfer_timeout: float = Field(default=3600, gt=0, le=86400)
    login_steps: list[dict] = Field(default_factory=list)
    login_flow: dict | None = None
    transport: dict | None = None
    jump: dict | None = None
    proxy: dict | None = None
    transfer: dict | None = None
    helper_dir: str = "~/.local/share/remote-mng"
    helper_max_log_bytes: int = Field(default=16 * 1024 * 1024, ge=4096, le=1024 * 1024 * 1024)
    helper_min_free_bytes: int = Field(default=8 * 1024 * 1024, ge=1, le=1024 * 1024 * 1024 * 1024)
    allowed_actions: list[str] | None = None

    @model_validator(mode="after")
    def validate_nested(self):
        import codecs
        try:
            codecs.lookup(self.encoding)
        except LookupError as exc:
            raise ValueError("Unknown terminal encoding") from exc
        if self.shell is None:
            self.shell = "unknown" if self.login_steps or self.login_flow else "posix" if self.protocol == "ssh" else "auto"
        for reference in (self.password_env, self.passphrase_env):
            if reference is not None and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", reference):
                raise ValueError("Credentials must use environment variable names")
        for field in ("password", "passphrase"):
            reference = getattr(self, field + "_ref")
            if reference is not None and not valid_reference(reference):
                raise ValueError("Credentials require a valid memory or encrypted-vault reference")
            if reference and getattr(self, field + "_env"):
                raise ValueError("Choose one credential source for each field")
        try:
            self._validate_routes()
            validate_login(self.login_steps, self.login_flow)
        except Exception as exc:
            raise ValueError("Invalid connection route or login flow") from exc
        for step in self.login_steps:
            if set(step) - {"expect", "send", "send_env", "send_ref", "newline", "timeout"}:
                raise ValueError("Unsupported login step field")
            if sum(key in step for key in ("send", "send_env", "send_ref")) > 1:
                raise ValueError("Choose one login input source")
            if not isinstance(step.get("expect"), str) or not step["expect"]:
                raise ValueError("Each login step requires an expect pattern")
            re.compile(step["expect"])
            if float(step.get("timeout", 15)) <= 0:
                raise ValueError("Login timeout must be positive")
        if self.transfer:
            if "transfer" in self.transfer:
                raise ValueError("Nested transfer configuration is not supported")
            base = self.model_dump(exclude_none=True)
            independent = self.protocol == "telnet" or self.login_steps or self.login_flow
            for key in (("transfer", "login_steps", "login_flow", "jump", "proxy", "port", "shell") if independent else ("transfer", "login_steps", "login_flow")):
                base.pop(key, None)
            base.update(self.transfer)
            base["protocol"] = "ssh"
            Target.model_validate(base)
        return self

    def _validate_routes(self):
        jump, proxy = self.jump, self.proxy
        if (jump and "transport" in jump) or (self.transfer and "transport" in self.transfer):
            raise ValueError("Only a primary SSH endpoint may own a transport")
        if self.transport is not None:
            from .extensions.contract import route_binding
            if (not route_binding(self.transport) or self.protocol != "ssh" or jump or proxy
                    or self.ssh_config or self.transfer):
                raise ValueError("Choose one pinned transport for a direct SSH endpoint")
        if jump and proxy:
            raise ValueError("Configure the proxy on the jump endpoint when using a jump")
        if (jump or proxy) and self.protocol != "ssh":
            raise ValueError(
                "Explicit jump/proxy routes require SSH; configure a separate SSH transfer endpoint for Telnet"
            )
        if jump:
            if any(jump.get(key) for key in ("jump", "transfer", "login_steps", "login_flow")):
                raise ValueError("Only one standard SSH jump endpoint is supported")
            Target.model_validate({**jump, "protocol": "ssh"})
        if proxy:
            if set(proxy) - {"type", "host", "port", "username_env", "password_env", "username_ref", "password_ref"}:
                raise ValueError("Invalid proxy fields")
            host = proxy.get("host")
            if proxy.get("type") not in ("http", "socks5") or not isinstance(host, str) or not host:
                raise ValueError("Proxy requires type and host")
            if not isinstance(proxy.get("port"), int) or not 1 <= proxy["port"] <= 65535:
                raise ValueError("Proxy port must be in [1,65535]")
            has_username = bool(proxy.get("username_env") or proxy.get("username_ref"))
            has_password = bool(proxy.get("password_env") or proxy.get("password_ref"))
            if has_username != has_password:
                raise ValueError("Proxy authentication requires both environment references")
            for key in ("username_env", "password_env"):
                name = proxy.get(key)
                if key in proxy and (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name)):
                    raise ValueError("Proxy credentials must be environment references")
            for key in ("username", "password"):
                reference = proxy.get(key + "_ref")
                if reference and (not valid_reference(reference) or proxy.get(key + "_env")):
                    raise ValueError("Proxy temporary credentials require one valid reference")


class ConsoleSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    local_log_max_bytes: int = Field(default=64 * 1024 * 1024, ge=4096, le=1024 * 1024 * 1024)
    default_timeout: float = Field(default=30, ge=5, le=60)


def atomic_json(path: Path, data: dict) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    with temp.open("w", encoding="utf-8") as out:
        if os.name != "nt":
            os.chmod(temp, 0o600)
        json.dump(data, out, ensure_ascii=False, indent=2)
        out.flush()
        os.fsync(out.fileno())
    temp.replace(path)


def ensure_config_compatible(home, version, *, extension_api=None):
    """Reject a program downgrade which cannot read saved device settings.

    Compatibility is checked without deleting fields, resolving secrets or
    rolling back the developer's configuration as a side effect.
    """
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        return
    selected_version = tuple(map(int, version.split(".")))
    if selected_version >= (0, 43, 0):
        return
    root = management_home(home).expanduser()
    path = root / "config.json"
    try:
        document = json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}
        targets = document.get("targets", {})
        if not isinstance(targets, dict):
            raise ValueError
    except (ValueError, OSError, AttributeError):
        raise RemoteError("config_version_incompatible", "The saved configuration could not be checked before changing versions") from None
    # Earlier extension-aware builds can share a core version with legacy
    # releases. Legacy Target rejects even a null transport as an extra field.
    if (not (type(extension_api) is int and extension_api == 1)
            and any(isinstance(value, dict) and "transport" in value for value in targets.values())):
        raise RemoteError("config_version_incompatible",
                          "Saved SSH transport routes require remote-mng 0.43.0 or a core supporting extension API 1",
                          {"selected_version": version, "minimum_version": "0.43.0", "configuration_changed": False})
    if selected_version < (0, 11, 1):
        def automatic_shell(value):
            if isinstance(value, dict):
                return value.get("shell") == "auto" or any(automatic_shell(item) for item in value.values())
            if isinstance(value, list):
                return any(automatic_shell(item) for item in value)
            return False
        if automatic_shell(targets):
            raise RemoteError("config_version_incompatible", "Automatic shell detection requires remote-mng 0.11.1 or later; review and restore compatible shell settings before downgrade",
                              {"selected_version": version, "minimum_version": "0.11.1", "configuration_changed": False})
    if selected_version < (0, 10, 0):
        # Check before the older version shortcuts. A legacy build cannot enforce
        # retired-device generations or resolve encrypted credential references.
        markers = (root / "device-lifecycle.json", root / "credentials" / "vault.json")
        if any(path.exists() or path.is_symlink() for path in markers):
            raise RemoteError("config_version_incompatible",
                              "Saved device identities or encrypted credentials require remote-mng 0.10.0 or later",
                              {"selected_version": version, "minimum_version": "0.10.0", "configuration_changed": False})
        def persistent_reference(value):
            if isinstance(value, dict):
                return any((key.endswith("_ref") and isinstance(item, str) and item.startswith("vault:"))
                           or persistent_reference(item) for key, item in value.items())
            if isinstance(value, list):
                return any(persistent_reference(item) for item in value)
            return False
        if persistent_reference(document):
            raise RemoteError("config_version_incompatible",
                              "Encrypted credential references require remote-mng 0.10.0 or later",
                              {"selected_version": version, "minimum_version": "0.10.0", "configuration_changed": False})
    if selected_version >= (0, 9, 0):
        return
    testing = document.get("testing", {})
    if not isinstance(testing, dict):
        raise RemoteError("config_version_incompatible", "Testing configuration could not be checked before changing versions")
    has_tests = bool(testing.get("devices") or testing.get("definitions"))
    database = root / "state.sqlite3"
    if database.is_file() and not has_tests:
        import sqlite3
        try:
            with open_readonly_database(database.resolve()) as connection:
                present = connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='testing_runs'").fetchone()
                has_tests = bool(present and connection.execute("SELECT 1 FROM testing_runs LIMIT 1").fetchone())
        except sqlite3.Error:
            raise RemoteError("config_version_incompatible", "Testing history could not be checked before changing versions") from None
    if has_tests:
        raise RemoteError("config_version_incompatible",
                          "Interactive testing configuration or history requires remote-mng 0.9.0 or later; an older version cannot enforce its resource holds",
                          {"selected_version": version, "minimum_version": "0.9.0", "configuration_changed": False})
    if selected_version >= (0, 7, 0):
        return
    fields = []
    def visit(value, prefix):
        if isinstance(value, dict):
            for key, item in value.items():
                location = prefix + "." + key
                if key in {"password_ref", "passphrase_ref", "username_ref", "send_ref"}:
                    fields.append(location)
                elif isinstance(item, (dict, list)):
                    visit(item, location)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                visit(item, prefix + "." + str(index))
    visit(targets, "targets")
    if fields:
        raise RemoteError("config_version_incompatible",
                          "Saved credential references require remote-mng 0.7.0 or later; review and restore a compatible configuration before selecting an older program",
                          {"selected_version": version, "minimum_version": "0.7.0", "fields": fields[:100],
                           "configuration_changed": False})


class Config:
    def __init__(self, home=None):
        self.home = home_path(home)
        self.path = self.home / "config.json"
        self.lock = FileLock(str(self.home / "config.lock"))
        self.extra_validators = {}
        self.mutation_guard = None
        self.mutation_audit = None
        self.mutation_committed = None
        self.document_transform = None
        self.before_target_remove = None
        self.after_target_remove = None

    def prepare_removals(self, before, after):
        """All guarded delete entrypoints share the same pre-commit cleanup."""
        if not self.before_target_remove:
            return {}
        removed = set(before.get("targets", {})) - set(after.get("targets", {}))
        cleanups = {}
        for name in sorted(removed):
            try:
                cleanups[name] = self.before_target_remove(name, before["targets"][name])
            except RemoteError as exc:
                if cleanups:
                    exc.details["removed_target_cleanup"] = cleanups
                raise
        return cleanups

    def complete_removals(self, cleanups):
        # Pauses and device runtime indexes change only after config commit.
        # A failed config write must not silently resume a paused device.
        if self.after_target_remove:
            for name, cleanup in cleanups.items():
                self.after_target_remove(name, cleanup)

    @staticmethod
    def removal_write_error(cleanups):
        for cleanup in cleanups.values():
            cleanup["local_complete"] = False
        details = {"removed": False, "removed_target_cleanup": cleanups}
        if len(cleanups) == 1:
            name, cleanup = next(iter(cleanups.items()))
            details.update(name=name, cleanup=cleanup)
        return RemoteError("target_cleanup_incomplete", "设备配置写入失败，配置仍保留；已清理的临时缓存不会恢复，可重试删除。", details)

    def _guard(self, name, before, after):
        if self.mutation_guard:
            self.mutation_guard(name, before, after)

    def _audit(self, action, name, before, after, revision):
        if self.mutation_committed:
            self.mutation_committed(name, before, after)
        if self.mutation_audit:
            self.mutation_audit(action, name, before, after, revision)

    def read(self):
        if not self.path.exists():
            return {"targets": {}, "profiles": {}}
        try:
            value = json.loads(self.path.read_text(encoding="utf-8-sig"))
            if not isinstance(value.get("targets", {}), dict) or not isinstance(value.get("profiles", {}), dict):
                raise ValueError("targets and profiles must be objects")
            return value
        except (ValueError, AttributeError) as exc:
            raise RemoteError("invalid_config", "Invalid config.json", {"reason": str(exc)}) from exc

    def put(self, name, config):
        if not re.fullmatch(r"[\w.-]{1,80}", name):
            raise RemoteError("invalid_target", "Target name must use letters, digits, _, . or -")
        try:
            target = Target.model_validate(config)
        except (ValidationError, ValueError, re.error) as exc:
            # Do not echo raw input: an invalid config may contain a plaintext password.
            raise RemoteError("invalid_target", "Invalid target configuration; use documented fields and credential references") from exc
        data = target.model_dump(exclude_none=True)
        data["port"] = endpoint_port(data)
        with self.lock:
            settings = self.read()
            before = settings.get("targets", {}).get(name)
            retain_host_keys(self.home, before, data)
            self._guard(name, before, data)
            settings.setdefault("targets", {})[name] = data
            atomic_json(self.path, settings)
            self._audit("target.put", name, before, data, self._revision(settings))
        return {"name": name, "config": data}

    def remove(self, name):
        with self.lock:
            settings = self.read()
            if name not in settings.get("targets", {}):
                raise RemoteError("target_not_found", f"Unknown target: {name}")
            before = settings["targets"][name]
            self._guard(name, before, None)
            original = self.read()
            del settings["targets"][name]
            if self.document_transform:
                settings = self.document_transform(original, settings)
            cleanups = self.prepare_removals(original, settings)
            try:
                atomic_json(self.path, settings)
            except Exception as exc:
                if cleanups:
                    raise self.removal_write_error(cleanups) from exc
                raise
            self._audit("target.remove", name, before, None, self._revision(settings))
            self.complete_removals(cleanups)
        return {"name": name, "removed": True, **({"cleanup": cleanups[name]} if name in cleanups else {})}

    @staticmethod
    def _revision(settings):
        return hashlib.sha256(json.dumps(settings, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()

    def snapshot_from(self, settings, name):
        if name not in settings.get("targets", {}):
            raise RemoteError("target_not_found", f"Unknown target: {name}")
        return {"name": name, "revision": self._revision(settings), "config": settings["targets"][name]}

    def snapshot(self, name):
        with self.lock:
            return self.snapshot_from(self.read(), name)

    def patch(self, name, patch, expected_revision, dry_run=True):
        """Validate a JSON merge patch, then optionally apply against an exact revision."""
        if not isinstance(patch, dict) or not isinstance(expected_revision, str) or not expected_revision:
            raise RemoteError("invalid_argument", "A patch object and the reviewed configuration revision are required")
        def merge(before, update):
            result = dict(before)
            for key, value in update.items():
                if value is None:
                    result.pop(key, None)
                elif isinstance(value, dict):
                    result[key] = merge(result.get(key, {}) if isinstance(result.get(key), dict) else {}, value)
                else:
                    result[key] = value
            return result
        with self.lock:
            settings = self.read()
            revision = self._revision(settings)
            if revision != expected_revision:
                raise RemoteError("config_conflict", "Configuration changed; inspect a fresh snapshot before applying a patch", {"revision": revision})
            before = settings.get("targets", {}).get(name)
            if before is None:
                raise RemoteError("target_not_found", f"Unknown target: {name}")
            try:
                after = Target.model_validate(merge(before, patch)).model_dump(exclude_none=True)
            except (ValueError, TypeError, re.error) as exc:
                raise RemoteError("invalid_target", "Patch is invalid; use documented fields and credential references") from exc
            after["port"] = endpoint_port(after)
            retain_host_keys(self.home, before, after, retain_missing=False)
            diff = [{"field": key, "before": before.get(key), "after": after.get(key)}
                    for key in sorted(set(before) | set(after)) if before.get(key) != after.get(key)]
            result = {"name": name, "revision": revision, "dry_run": dry_run, "diff": diff, "config": after}
            self._guard(name, before, after)
            if not dry_run and diff:
                backup_dir = self.home / "config-backups"
                backup_dir.mkdir(mode=0o700, exist_ok=True)
                backup = backup_dir / (revision[:16] + "-" + uuid.uuid4().hex[:8] + ".json")
                atomic_json(backup, settings)
                settings["targets"][name] = after
                atomic_json(self.path, settings)
                result.update({"revision": self._revision(settings), "backup_path": str(backup)})
                self._audit("target.patch", name, before, after, result["revision"])
            return result

    def target(self, name, action=None):
        raw = self.read().get("targets", {}).get(name)
        if raw is None:
            raise RemoteError("target_not_found", f"Unknown target: {name}")
        try:
            result = Target.model_validate(raw).model_dump(exclude_none=True)
        except ValueError as exc:
            raise RemoteError("invalid_config", f"Invalid configuration for {name}") from exc
        result["port"] = endpoint_port(result)
        allowed = result.get("allowed_actions")
        if action and allowed is not None and action not in allowed:
            raise RemoteError("action_denied", f"Target {name} does not allow {action}")
        return result

    def profile(self, value):
        if value is None:
            return {}
        if isinstance(value, str):
            result = self.read().get("profiles", {}).get(value)
            if result is None:
                raise RemoteError("profile_not_found", f"Unknown profile: {value}")
        elif isinstance(value, dict):
            result = value
        else:
            raise RemoteError("invalid_profile", "Profile must be a name or JSON object")
        if set(result) - {"name", "enter", "prompt", "exit", "exit_prompt", "timeout"}:
            raise RemoteError("invalid_profile", "Unknown profile field")
        for key in ("name", "enter", "prompt", "exit", "exit_prompt"):
            if key in result and not isinstance(result[key], str):
                raise RemoteError("invalid_profile", "Profile commands and patterns must be strings")
        if not isinstance(result.get("timeout", 15), (int, float)) or not 0 < result.get("timeout", 15) <= 60:
            raise RemoteError("invalid_profile", "Profile timeout must be in (0,60]")
        return result

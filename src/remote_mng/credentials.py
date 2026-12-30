"""Credential references, temporary values and an encrypted local vault.

Values never enter configuration, audit or UI responses. Memory references keep
their restart lifetime; persistent references are immutable versions so a failed
configuration transaction cannot rotate a password used by older configuration.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
import hashlib
import logging
import os
from pathlib import Path
import re
import threading
import uuid
import weakref

from . import credential_storage as storage
from .errors import RemoteError

_VALUES: dict[str, str] = {}
_VAULTS = weakref.WeakValueDictionary()
_MEMORY_REFERENCE = re.compile(r"memory:[0-9a-f]{20}:[A-Za-z0-9_.-]{1,80}\Z")
_VAULT_REFERENCE = re.compile(r"vault:([0-9a-f]{20}):[0-9a-f]{32}\Z")


def valid_reference(value):
    return isinstance(value, str) and bool(_MEMORY_REFERENCE.fullmatch(value) or _VAULT_REFERENCE.fullmatch(value))


def reference_readiness(reference):
    match = _VAULT_REFERENCE.fullmatch(reference) if isinstance(reference, str) else None
    if match:
        vault = _VAULTS.get(match[1])
        state = vault.status()["state"] if vault else "unavailable"
        available = bool(vault and state == "ready" and reference in vault._saved)
        return {"reference": reference, "storage": "persistent", "available": available,
                "locked": state == "locked", "vault_state": state, "expires": None}
    return {"reference": reference, "storage": "memory", "available": isinstance(reference, str) and reference in _VALUES,
            "locked": False, "expires": "manager_restart"}


def resolve_reference(reference):
    match = _VAULT_REFERENCE.fullmatch(reference) if isinstance(reference, str) else None
    if match:
        vault = _VAULTS.get(match[1])
        if not vault:
            raise RemoteError("credential_missing", "The saved credential belongs to an unavailable workspace")
        return vault.resolve(reference)
    if not valid_reference(reference) or reference not in _VALUES:
        raise RemoteError("credential_missing", "The temporary credential is unavailable; enter it again and choose remember password")
    return _VALUES[reference]


def resolve(config, field):
    reference_field = field[:-4] + "_ref" if field.endswith("_env") else field
    if config.get(reference_field):
        return resolve_reference(config[reference_field])
    name = config.get(field)
    if not name:
        return None
    if name not in os.environ:
        raise RemoteError("credential_missing", f"Environment variable {name!r} is not set")
    return os.environ[name]


@dataclass(repr=False)
class CredentialBatch:
    """Internal transaction capability. Never send this object to a client."""
    references: dict[str, str]
    _owner: object = field(repr=False)
    _entries: dict = field(repr=False)
    _base_generation: str | None = field(repr=False)
    _before_raw: bytes | None = field(default=None, repr=False)
    _before_document: dict | None = field(default=None, repr=False)
    _before_saved: dict | None = field(default=None, repr=False)
    _committed_raw: bytes | None = field(default=None, repr=False)
    _rolled_back: bool = False


class CredentialVault:
    def __init__(self, home):
        self.scope = hashlib.sha256(str(home).encode()).hexdigest()[:20]
        self.entries: dict[str, str] = {}
        self._memory_generation = uuid.uuid4().hex
        self.file = storage.VaultFile(home)
        self.path = self.file.path
        self._lock = threading.RLock()
        self._backend = storage.detect_backend()
        self._document = None
        self._raw = None
        self._key = None
        self._saved = {}
        self._error = None
        self._initial_generation = None
        _VAULTS[self.scope] = self
        try:
            self._raw = self.file.read()
            if self._raw is not None:
                self._document = storage.parse_document(self._raw, self.scope)
                if self._document["protection"]["kind"] != "passphrase":
                    self.unlock()
        except RemoteError as exc:
            self._error = exc.code

    @staticmethod
    def validate_name(name):
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", name):
            raise RemoteError("invalid_credential", "Credential name must contain 1..80 letters, digits, '.', '_' or '-'")

    def reference(self, name):
        """Legacy temporary reference, without a persistent side effect."""
        self.validate_name(name)
        return f"memory:{self.scope}:{name}"

    @staticmethod
    def validate_value(value):
        if not isinstance(value, str) or not value or len(value) > 65536 or "\x00" in value:
            raise RemoteError("invalid_credential", "A nonempty credential of at most 65536 characters is required")

    def status(self):
        """Cached readiness only: no decryption, OS probe or file creation."""
        with self._lock:
            configured = self._document is not None or self._raw is not None or self._error is not None
            kind = self._document["protection"]["kind"] if self._document else self._backend["kind"]
            if self._error == "credential_store_corrupt":
                state = "corrupt"
            elif self._error and self._error != "credential_locked":
                state = "unavailable"
            elif not configured:
                state = "unconfigured"
            elif self._key is None:
                state = "locked"
            else:
                state = "ready"
            return {"state": state, "configured": configured, "backend": kind,
                    "automatic_unlock": kind != "passphrase", "requires_passphrase": kind == "passphrase",
                    "entry_count": self._document.get("entry_count", 0) if self._document else 0,
                    "error_code": self._error}

    def _require_ready(self):
        state = self.status()["state"]
        if state == "ready":
            return
        if state == "unconfigured":
            raise RemoteError("credential_setup_required", "Enable remembered passwords before saving this credential",
                              {"requires_passphrase": self.status()["requires_passphrase"]})
        if state == "locked":
            raise RemoteError("credential_locked", "Unlock remembered passwords once before continuing")
        raise RemoteError(self._error or "credential_store_unavailable", "Saved credentials could not be opened; the existing vault was preserved")

    def setup(self, passphrase=None):
        prepared = self.prepare_setup(passphrase)
        try:
            return self.finish_setup(prepared)
        finally:
            self.discard_unused_setup(prepared)

    def discard_unused_setup(self, prepared):
        _, protection = prepared
        if protection["kind"] != "secret_service":
            return
        with self._lock:
            if (self._document or {}).get("protection") == protection:
                return
            backend = self._backend
        try:
            storage.discard_key(protection, self.scope, backend)
        except RemoteError as exc:
            logging.getLogger(__name__).warning("Unused keyring item cleanup failed (%s)", exc.code)

    def prepare_setup(self, passphrase=None):
        with self._lock:
            if self._document is not None or self._raw is not None or self._error is not None:
                raise RemoteError("credential_already_configured", "The credential vault already exists; unlock it instead of replacing it")
            if self.file.read() is not None:
                raise RemoteError("credential_conflict", "A credential vault was created elsewhere; refresh before continuing")
            backend = self._backend
        key = os.urandom(32)
        try:
            protection = storage.protect_key(key, self.scope, backend, passphrase)
        except RemoteError as exc:
            with self._lock:
                if passphrase is None and backend["kind"] != "passphrase" and self._document is None:
                    # An executable's presence is not proof that user/session
                    # protection works. Cache a failed first attempt and expose
                    # the explicit passphrase alternative for this empty vault.
                    self._backend = {"kind": "passphrase", "automatic_unlock": False,
                                     "unavailable_reason": exc.code}
            raise
        return key, protection

    def finish_setup(self, prepared):
        key, protection = prepared
        with self._lock:
            if self._document is not None or self._error is not None:
                raise RemoteError("credential_conflict", "Credential protection changed during setup")
            document = storage.encrypt_document({}, key, protection, self.scope)
            raw = storage.serialize(document)
            self.file.write(raw, None)
            self._key, self._saved, self._document, self._raw = key, {}, document, raw
            self._initial_generation = document["generation"]
            self._error = None
            _VAULTS[self.scope] = self
            return self.status()

    def unlock(self, passphrase=None):
        with self._lock:
            try:
                raw = self.file.read()
                if raw is None:
                    raise RemoteError("credential_setup_required", "No saved credential vault exists")
                document = storage.parse_document(raw, self.scope)
                key = storage.unprotect_key(document["protection"], self.scope, self._backend, passphrase)
                saved = storage.decrypt_document(document, key, self.scope)
            except RemoteError as exc:
                if self._key is None and exc.code not in {"credential_unlock_failed", "invalid_vault_passphrase", "credential_setup_required"}:
                    self._error = exc.code
                raise
            self._key, self._saved, self._document, self._raw = key, saved, document, raw
            self._error = None
            _VAULTS[self.scope] = self
            return self.status()

    def lock(self):
        with self._lock:
            self._key = None
            self._saved = {}
            return self.status()

    def resolve(self, reference):
        with self._lock:
            self._require_ready()
            entry = self._saved.get(reference)
            if not entry:
                raise RemoteError("credential_missing", "This remembered password is unavailable; update it in the device form")
            return entry["value"]

    def prepare_batch(self, items):
        """Validate and allocate immutable references, with no disk/OS writes."""
        with self._lock:
            if not isinstance(items, list) or not 1 <= len(items) <= 100:
                raise RemoteError("invalid_credential", "A credential batch requires 1..100 entries")
            references, entries = {}, {}
            for item in items:
                if (not isinstance(item, dict) or set(item) - {"name", "value", "reference"}
                        or ("value" in item) == ("reference" in item)):
                    raise RemoteError("invalid_credential", "Each credential needs a name and either a value or existing reference")
                name = item.get("name")
                self.validate_name(name)
                if name in references:
                    raise RemoteError("invalid_credential", "Credential names in one save must be unique")
                if "reference" in item:
                    if not isinstance(item["reference"], str) or not item["reference"].startswith((f"memory:{self.scope}:", f"vault:{self.scope}:")):
                        raise RemoteError("invalid_credential", "A credential can only be remembered in its existing workspace")
                value = item["value"] if "value" in item else resolve_reference(item["reference"])
                self.validate_value(value)
                reference = f"vault:{self.scope}:{uuid.uuid4().hex}"
                references[name] = reference
                entries[reference] = {"name": name, "value": value}
            return CredentialBatch(references, self, entries,
                                   self._document["generation"] if self._document else None)

    def commit_batch(self, batch):
        with self._lock:
            if not isinstance(batch, CredentialBatch) or batch._owner is not self or batch._rolled_back:
                raise RemoteError("invalid_credential_batch", "Use a credential batch prepared by this workspace")
            self._require_ready()
            if batch._committed_raw is not None:
                if self._raw != batch._committed_raw:
                    raise RemoteError("credential_conflict", "Saved credentials changed after this batch")
                return {"references": dict(batch.references), "storage": "persistent", "available": True, "expires": None}
            current = self._document["generation"]
            after_setup = batch._base_generation is None and current == self._initial_generation and not self._saved
            if batch._base_generation != current and not after_setup:
                raise RemoteError("credential_conflict", "Saved credentials changed after preview; refresh before saving")
            saved = copy.deepcopy(self._saved)
            saved.update(batch._entries)
            if len(saved) > 4096:
                raise RemoteError("credential_store_full", "Remove unused remembered passwords before storing more")
            document = storage.encrypt_document(saved, self._key, self._document["protection"], self.scope)
            raw = storage.serialize(document)
            before_raw, before_document, before_saved = self._raw, self._document, self._saved
            self.file.write(raw, before_raw)
            batch._before_raw, batch._before_document, batch._before_saved = before_raw, before_document, before_saved
            batch._committed_raw = raw
            self._saved, self._document, self._raw = saved, document, raw
            return {"references": dict(batch.references), "storage": "persistent", "available": True, "expires": None}

    def rollback_batch(self, batch):
        with self._lock:
            if not isinstance(batch, CredentialBatch) or batch._owner is not self:
                raise RemoteError("invalid_credential_batch", "Use a credential batch prepared by this workspace")
            if batch._rolled_back or batch._committed_raw is None:
                batch._rolled_back = True
                return {"rolled_back": True, "changed": False}
            if self._raw != batch._committed_raw:
                raise RemoteError("credential_conflict", "A newer credential write prevents rollback; existing values were preserved")
            self.file.write(batch._before_raw, batch._committed_raw)
            self._raw, self._document = batch._before_raw, batch._before_document
            # Rolling back must not unlock a vault which the user just locked.
            self._saved = batch._before_saved if self._key is not None else {}
            batch._rolled_back = True
            batch._entries.clear()
            batch._before_saved = None
            return {"rolled_back": True, "changed": True}

    def set(self, name, value, storage="memory"):
        with self._lock:
            if storage == "persistent":
                batch = self.prepare_batch([{"name": name, "value": value}])
                self.commit_batch(batch)
                return {"name": name, "reference": batch.references[name], "storage": "persistent", "available": True, "expires": None}
            if storage != "memory":
                raise RemoteError("invalid_credential", "Choose memory or persistent credential storage")
            reference = self.reference(name)
            self.validate_value(value)
            self.entries[name] = reference
            _VALUES[reference] = value
            self._memory_generation = uuid.uuid4().hex
            return {"name": name, "reference": reference, "storage": "memory", "available": True, "expires": "manager_restart"}

    def remember(self, reference, name=None):
        """Prepare migration only; the caller commits alongside its config."""
        name = name or next((name for name, ref in self.entries.items() if ref == reference), None)
        if name is None and reference in self._saved:
            name = self._saved[reference]["name"]
        return self.prepare_batch([{"name": name, "reference": reference}])

    def review_revision(self, config_revision):
        # A temporary reference can be reused after rotation or manager restart.
        # Bind deletion and persistence to those changes without hashing a secret.
        with self._lock:
            return hashlib.sha256(f"{config_revision}:{self._memory_generation}".encode()).hexdigest()

    def delete_reviewed(self, reference, *, config_revision, expected_revision, confirmed):
        with self._lock:
            if not valid_reference(reference) or confirmed is not True:
                raise RemoteError("confirmation_required", "Confirm the exact reference from credential list")
            if expected_revision != self.review_revision(config_revision):
                raise RemoteError("config_conflict", "Review credential usage again before deleting")
            return self.delete(reference)

    def delete(self, name):
        with self._lock:
            is_reference = valid_reference(name)
            if not is_reference:
                self.validate_name(name)
            persistent = bool(_VAULT_REFERENCE.fullmatch(name)) if isinstance(name, str) else False
            inspect_persistent = not is_reference and self._document and (
                self.status()["state"] == "ready" or name not in self.entries)
            if persistent or inspect_persistent:
                self._require_ready()
                matching = [ref for ref, entry in self._saved.items() if (ref == name if persistent else entry["name"] == name)]
                if matching:
                    saved = {ref: entry for ref, entry in self._saved.items() if ref not in matching}
                    document = storage.encrypt_document(saved, self._key, self._document["protection"], self.scope)
                    raw = storage.serialize(document)
                    self.file.write(raw, self._raw)
                    self._saved, self._document, self._raw = saved, document, raw
            else:
                matching = []
            temporary = [key for key, ref in self.entries.items() if (ref == name if is_reference else key == name)]
            for key in temporary:
                _VALUES.pop(self.entries.pop(key), None)
            if temporary:
                self._memory_generation = uuid.uuid4().hex
            return {"name": name, "removed": bool(matching or temporary)}

    def list(self):
        with self._lock:
            temporary = [{"name": name, "reference": reference, "available": reference in _VALUES,
                          "storage": "memory", "expires": "manager_restart", "locked": False}
                         for name, reference in sorted(self.entries.items())]
            persistent = [{"name": entry["name"], "reference": reference, "available": True,
                           "storage": "persistent", "expires": None, "locked": False}
                          for reference, entry in self._saved.items()]
            return temporary + persistent

    def clear(self):
        """Close process-local values; persisted encrypted values survive."""
        with self._lock:
            for reference in self.entries.values():
                _VALUES.pop(reference, None)
            self.entries.clear()
            self._memory_generation = uuid.uuid4().hex
            self.lock()
            if _VAULTS.get(self.scope) is self:
                _VAULTS.pop(self.scope, None)


def authentication(config):
    """Readiness only; never return or decrypt a credential's value."""
    entries = []
    def visit(value, path):
        if isinstance(value, list):
            for index, item in enumerate(value):
                visit(item, f"{path}.{index}")
        elif isinstance(value, dict):
            for name, item in value.items():
                location = f"{path}.{name}" if path else name
                if name in {"password_env", "passphrase_env", "username_env", "send_env"} and item:
                    entries.append({"field": location, "reference": item, "storage": "environment",
                                    "available": bool(os.environ.get(item)), "locked": False})
                elif name in {"password_ref", "passphrase_ref", "username_ref", "send_ref"} and item:
                    entries.append({"field": location, **reference_readiness(item)})
                elif name == "client_keys" and item:
                    entries.extend({"field": location, "path": key, "storage": "key_file",
                                    "available": Path(key).expanduser().is_file(), "locked": False} for key in item)
                elif isinstance(item, (dict, list)):
                    visit(item, location)
    visit(config, "")
    missing = [entry for entry in entries if not entry["available"]]
    state = "locked" if missing and all(entry.get("locked") for entry in missing) else "missing" if missing else "ready"
    return {"state": state, "references": entries, "default_ssh_authentication": not bool(entries)}

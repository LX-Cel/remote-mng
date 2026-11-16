"""Private encrypted-vault files and bounded, noninteractive key protection.

This module never stores a plaintext data key beside the vault. OS protection
uses the current user, while the portable fallback derives a wrapping key from
a passphrase which is never persisted. Secret Service reads deliberately avoid
the `--unlock` flag, so background startup cannot open a keyring prompt.
"""
from __future__ import annotations

import base64
import csv
import ctypes
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import uuid

from filelock import FileLock, Timeout
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from .errors import RemoteError


MAX_FILE_BYTES = 16 * 1024 * 1024
_SCRYPT_N = 2 ** 17
_TIMEOUT = 10
_KINDS = {"dpapi", "wsl_dpapi", "secret_service", "passphrase"}


def encode(value):
    return base64.b64encode(value).decode("ascii")


def decode(value, *, length=None, maximum=MAX_FILE_BYTES):
    try:
        if not isinstance(value, str) or len(value) > maximum * 2:
            raise ValueError()
        result = base64.b64decode(value, validate=True)
        if len(result) > maximum or (length is not None and len(result) != length):
            raise ValueError()
        return result
    except (ValueError, TypeError):
        raise RemoteError("credential_store_corrupt", "The saved credential vault is invalid; preserve it before recovery") from None


def _run(arguments, *, data=None, output="utf8"):
    """Never pass a secret in argv or include subprocess output in errors."""
    kwargs = {"input": data.encode("utf-8") if isinstance(data, str) else data,
              "capture_output": True, "timeout": _TIMEOUT}
    if data is None:
        kwargs["stdin"] = subprocess.DEVNULL
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        result = subprocess.run(arguments, **kwargs)
        if result.returncode or not isinstance(result.stdout, bytes) or len(result.stdout) > 65536:
            raise ValueError()
        if output == "ignore":
            return ""
        return result.stdout.decode("ascii" if output == "ascii" else "utf-8",
                                    errors="replace" if output == "replace" else "strict")
    except (OSError, ValueError, UnicodeError, subprocess.SubprocessError):
        raise RemoteError("credential_store_unavailable", "The system credential protection is unavailable; no password was discarded") from None


def _wsl_powershell():
    if os.name == "nt":
        return None
    try:
        wsl = bool(os.environ.get("WSL_INTEROP") or "microsoft" in Path("/proc/sys/kernel/osrelease").read_text().lower())
    except OSError:
        wsl = False
    return shutil.which("powershell.exe") if wsl else None


def detect_backend():
    """Only inspect local capabilities; never invoke a store or unlock action."""
    if os.name == "nt":
        return {"kind": "dpapi", "automatic_unlock": True}
    executable = _wsl_powershell()
    if executable:
        return {"kind": "wsl_dpapi", "executable": executable, "automatic_unlock": True}
    secret_tool, gdbus = shutil.which("secret-tool"), shutil.which("gdbus")
    if secret_tool and gdbus and os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        return {"kind": "secret_service", "executable": secret_tool, "gdbus": gdbus, "automatic_unlock": True}
    return {"kind": "passphrase", "automatic_unlock": False}


def _dpapi(value, entropy, *, decrypt=False):
    if os.name != "nt":
        raise RemoteError("credential_store_unavailable", "Windows user protection is unavailable in this environment")

    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    def blob(data):
        buffer = ctypes.create_string_buffer(data)
        return Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))), buffer

    source, source_buffer = blob(value)
    extra, extra_buffer = blob(entropy)
    output = Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    function = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob),
                         ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(Blob)]
    function.restype = ctypes.c_int
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    # CRYPTPROTECT_UI_FORBIDDEN, without CRYPTPROTECT_LOCAL_MACHINE.
    if not function(ctypes.byref(source), None, ctypes.byref(extra), None, None, 1, ctypes.byref(output)):
        raise RemoteError("credential_store_unavailable", "This Windows user could not unlock the saved credential key")
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        kernel.LocalFree(output.data)
        # The buffers must remain alive until CryptProtect/UnprotectData returns.
        del source_buffer, extra_buffer


_WSL_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
try {
  Add-Type -AssemblyName System.Security
  $request = [Console]::In.ReadToEnd() | ConvertFrom-Json
  $bytes = [Convert]::FromBase64String($request.data)
  $entropy = [Convert]::FromBase64String($request.entropy)
  $scope = [System.Security.Cryptography.DataProtectionScope]::CurrentUser
  if ($request.operation -eq 'protect') {
    $result = [System.Security.Cryptography.ProtectedData]::Protect($bytes, $entropy, $scope)
  } elseif ($request.operation -eq 'unprotect') {
    $result = [System.Security.Cryptography.ProtectedData]::Unprotect($bytes, $entropy, $scope)
  } else { exit 1 }
  [Console]::Out.Write([Convert]::ToBase64String($result))
} catch { exit 1 }
"""


def _wsl_dpapi(value, entropy, backend, *, decrypt=False):
    executable = backend.get("executable") or _wsl_powershell()
    if not executable:
        raise RemoteError("credential_store_unavailable", "Windows protection is unavailable; enable WSL interop for this saved vault")
    command = encode(_WSL_SCRIPT.encode("utf-16-le"))
    # WSL already connects this console process through noninteractive pipes.
    # -WindowStyle Hidden can hang Windows PowerShell under WSL interop; do not
    # create another process or window to work around it.
    output = _run([executable, "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
                  data=json.dumps({"operation": "unprotect" if decrypt else "protect", "data": encode(value), "entropy": encode(entropy)}),
                  output="ascii")
    return decode(output.strip(), maximum=65536)


def _secret_command(backend):
    executable = backend.get("executable") or shutil.which("secret-tool")
    if not executable or not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        raise RemoteError("credential_store_unavailable", "The user Secret Service is unavailable; saved passwords were preserved")
    return executable


def _secret_store(key, scope, backend):
    executable = _secret_command(backend)
    gdbus = backend.get("gdbus") or shutil.which("gdbus")
    if not gdbus:
        raise RemoteError("credential_store_unavailable", "Noninteractive keyring readiness could not be checked")
    locked = _run([gdbus, "call", "--session", "--dest", "org.freedesktop.secrets", "--object-path",
                   "/org/freedesktop/secrets/aliases/default", "--method", "org.freedesktop.DBus.Properties.Get",
                   "org.freedesktop.Secret.Collection", "Locked"]).strip()
    if not re.fullmatch(r"\(<false>,?\)", locked):
        raise RemoteError("credential_locked", "Unlock the system keyring or choose a vault passphrase before saving passwords")
    key_id = uuid.uuid4().hex
    _run([executable, "store", "--label=remote-mng credential key", "--collection=default",
          "application", "remote-mng", "scope", scope, "key_id", key_id], data=encode(key))
    return {"kind": "secret_service", "key_id": key_id}


def discard_key(protection, scope, backend):
    key_id = protection.get("key_id")
    if protection.get("kind") == "secret_service" and isinstance(key_id, str) and re.fullmatch(r"[0-9a-f]{32}", key_id):
        _run([_secret_command(backend), "clear", "application", "remote-mng", "scope", scope, "key_id", key_id])


def _secret_load(protection, scope, backend):
    key_id = protection.get("key_id")
    if not isinstance(key_id, str) or not re.fullmatch(r"[0-9a-f]{32}", key_id):
        raise RemoteError("credential_store_corrupt", "The saved keyring reference is invalid")
    # GNOME's search only adds SECRET_SEARCH_UNLOCK when --unlock is given.
    # Unlike lookup, this path cannot silently request an interactive unlock.
    output = _run([_secret_command(backend), "search", "application", "remote-mng", "scope", scope, "key_id", key_id])
    secrets = re.findall(r"^secret = ([A-Za-z0-9+/=]+)$", output, re.MULTILINE)
    if len(secrets) != 1:
        raise RemoteError("credential_locked", "Unlock the system keyring, then retry unlocking the saved credentials")
    return decode(secrets[0], length=32)


def validate_passphrase(value):
    if not isinstance(value, str) or not 8 <= len(value) <= 1024 or "\x00" in value:
        raise RemoteError("invalid_vault_passphrase", "Use a vault passphrase containing 8..1024 characters")


def _derive(passphrase, salt):
    validate_passphrase(passphrase)
    return Scrypt(salt=salt, length=32, n=_SCRYPT_N, r=8, p=1).derive(passphrase.encode("utf-8"))


def protect_key(key, scope, backend, passphrase=None):
    entropy = ("remote-mng-vault-key-v1:" + scope).encode("ascii")
    kind = "passphrase" if passphrase is not None else backend["kind"]
    if kind == "passphrase":
        if passphrase is None:
            raise RemoteError("credential_setup_required", "Set one vault passphrase to remember passwords on this system",
                              {"requires_passphrase": True})
        salt, nonce = os.urandom(16), os.urandom(12)
        wrapped = AESGCM(_derive(passphrase, salt)).encrypt(nonce, key, entropy)
        return {"kind": kind, "salt": encode(salt), "nonce": encode(nonce), "wrapped_key": encode(wrapped),
                "kdf": "scrypt", "n": _SCRYPT_N, "r": 8, "p": 1}
    if kind == "dpapi":
        return {"kind": kind, "wrapped_key": encode(_dpapi(key, entropy))}
    if kind == "wsl_dpapi":
        return {"kind": kind, "wrapped_key": encode(_wsl_dpapi(key, entropy, backend))}
    if kind == "secret_service":
        return _secret_store(key, scope, backend)
    raise RemoteError("credential_store_unavailable", "No supported password protection is available")


def unprotect_key(protection, scope, backend, passphrase=None):
    kind = protection.get("kind")
    entropy = ("remote-mng-vault-key-v1:" + scope).encode("ascii")
    if kind not in _KINDS:
        raise RemoteError("credential_store_corrupt", "The saved credential protection is unsupported")
    if kind == "passphrase":
        if passphrase is None:
            raise RemoteError("credential_locked", "Unlock saved credentials once with the vault passphrase")
        if (protection.get("kdf"), protection.get("n"), protection.get("r"), protection.get("p")) != ("scrypt", _SCRYPT_N, 8, 1):
            raise RemoteError("credential_store_corrupt", "The saved credential derivation parameters are unsupported")
        salt, nonce = decode(protection.get("salt"), length=16), decode(protection.get("nonce"), length=12)
        try:
            result = AESGCM(_derive(passphrase, salt)).decrypt(nonce, decode(protection.get("wrapped_key")), entropy)
        except InvalidTag:
            raise RemoteError("credential_unlock_failed", "The vault passphrase is incorrect or the saved key is damaged; the vault was preserved") from None
    elif kind == "dpapi":
        result = _dpapi(decode(protection.get("wrapped_key"), maximum=65536), entropy, decrypt=True)
    elif kind == "wsl_dpapi":
        result = _wsl_dpapi(decode(protection.get("wrapped_key"), maximum=65536), entropy, backend, decrypt=True)
    else:
        result = _secret_load(protection, scope, backend)
    if len(result) != 32:
        raise RemoteError("credential_store_corrupt", "The saved credential key is invalid")
    return result


class VaultFile:
    """An owned, private file. Reads and previews never create directories."""

    def __init__(self, home):
        self.directory = Path(home) / "credentials"
        self.path = self.directory / "vault.json"

    def _check(self):
        try:
            for path in (self.directory, self.path):
                reparse = path.exists() and getattr(path.lstat(), "st_file_attributes", 0) & 0x400
                if path.is_symlink() or reparse:
                    raise RemoteError("credential_store_permissions", "Credential storage must not be a symbolic link")
                if path.exists() and os.name != "nt":
                    info = path.stat()
                    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
                        raise RemoteError("credential_store_permissions", "Credential storage must be private to the current system user")
        except OSError:
            raise RemoteError("credential_store_permissions", "Credential storage permissions could not be checked") from None

    def read(self):
        self._check()
        if not self.path.exists():
            return None
        try:
            if not self.path.is_file() or self.path.stat().st_size > MAX_FILE_BYTES:
                raise ValueError()
            with self.path.open("rb") as stream:
                raw = stream.read(MAX_FILE_BYTES + 1)
            if len(raw) > MAX_FILE_BYTES:
                raise ValueError()
            return raw
        except (OSError, ValueError):
            raise RemoteError("credential_store_corrupt", "The saved credential vault cannot be read; it was preserved") from None

    def _make_private(self):
        if self.directory.exists():
            self._check()
        else:
            self.directory.mkdir(parents=True, mode=0o700)
        if os.name == "nt":
            # Match the runtime directory's current-user-only ACL policy.
            identity = _run(["whoami", "/user", "/fo", "csv", "/nh"], output="replace")
            try:
                sid = next(csv.reader(identity.splitlines()))[1]
                if not re.fullmatch(r"S-1-[0-9-]+", sid):
                    raise ValueError()
                _run(["icacls", str(self.directory), "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F"], output="ignore")
            except (ValueError, IndexError, StopIteration):
                raise RemoteError("credential_store_permissions", "The credential directory could not be restricted to this user") from None

    def write(self, raw, expected):
        if self.read() != expected:
            raise RemoteError("credential_conflict", "Saved credentials changed; refresh before saving again")
        if not isinstance(raw, bytes) or len(raw) > MAX_FILE_BYTES:
            raise RemoteError("credential_store_full", "The encrypted credential vault exceeds its size limit")
        try:
            self._make_private()
            with FileLock(str(self.directory / "vault.lock"), timeout=3):
                self._write_locked(raw, expected)
        except Timeout:
            raise RemoteError("credential_conflict", "Another credential write is in progress; retry after refreshing") from None
        except OSError:
            raise RemoteError("credential_storage_failed", "Credential storage is not writable; existing passwords were preserved") from None

    def _write_locked(self, raw, expected):
        if self.read() != expected:
            raise RemoteError("credential_conflict", "Saved credentials changed; refresh before saving again")
        temp = self.directory / (".vault-" + uuid.uuid4().hex)
        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(temp, flags, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            # Recheck after preparing the candidate; callers also serialize the
            # in-memory transaction. Other writers must never be overwritten.
            if self.read() != expected:
                raise RemoteError("credential_conflict", "Saved credentials changed; refresh before saving again")
            os.replace(temp, self.path)
        except OSError:
            raise RemoteError("credential_storage_failed", "Saved credentials could not be written; existing passwords were preserved") from None
        finally:
            if temp.exists():
                temp.unlink()


def serialize(document):
    return (json.dumps(document, ensure_ascii=True, separators=(",", ":")) + "\n").encode("utf-8")


def parse_document(raw, scope):
    try:
        document = json.loads(raw)
        if (not isinstance(document, dict) or document.get("format") != 1 or document.get("scope") != scope
                or not re.fullmatch(r"[0-9a-f]{32}", document.get("generation", ""))
                or not isinstance(document.get("protection"), dict)
                or document["protection"].get("kind") not in _KINDS
                or type(document.get("entry_count")) is not int or not 0 <= document["entry_count"] <= 4096):
            raise ValueError()
        decode(document.get("nonce"), length=12)
        decode(document.get("ciphertext"))
        return document
    except (ValueError, TypeError, KeyError, UnicodeError):
        raise RemoteError("credential_store_corrupt", "The saved credential vault format is invalid; it was preserved") from None


def encrypt_document(entries, key, protection, scope):
    plaintext = serialize(entries)
    nonce = os.urandom(12)
    document = {"format": 1, "scope": scope, "generation": uuid.uuid4().hex, "protection": protection,
                "nonce": encode(nonce), "entry_count": len(entries)}
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, _associated_data(document))
    return {**document, "ciphertext": encode(ciphertext)}


def _associated_data(document):
    header = {key: document[key] for key in ("format", "scope", "generation", "protection", "entry_count")}
    return json.dumps(header, sort_keys=True, separators=(",", ":")).encode("utf-8")


def decrypt_document(document, key, scope):
    try:
        plaintext = AESGCM(key).decrypt(decode(document["nonce"], length=12), decode(document["ciphertext"]),
                                       _associated_data(document))
        entries = json.loads(plaintext)
        if not isinstance(entries, dict) or len(entries) != document["entry_count"]:
            raise ValueError()
        for reference, entry in entries.items():
            if (not re.fullmatch(r"vault:" + re.escape(scope) + r":[0-9a-f]{32}", reference)
                    or not isinstance(entry, dict) or set(entry) != {"name", "value"}
                    or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", entry["name"])
                    or not isinstance(entry["value"], str) or not 0 < len(entry["value"]) <= 65536 or "\x00" in entry["value"]):
                raise ValueError()
        return entries
    except (InvalidTag, ValueError, KeyError, TypeError, UnicodeError):
        raise RemoteError("credential_store_corrupt", "The saved credential vault failed integrity validation; it was preserved") from None

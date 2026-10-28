"""Synthetic-only vault lifecycle, transaction and OS-protection boundaries."""
import json
import os
from types import SimpleNamespace
import uuid

import pytest

from remote_mng import credential_storage as storage
from remote_mng import credentials
from remote_mng.credentials import CredentialVault, authentication, resolve_reference
from remote_mng.errors import RemoteError


PASSPHRASE = "synthetic master passphrase"


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "detect_backend", lambda: {"kind": "passphrase", "automatic_unlock": False})
    value = CredentialVault(tmp_path)
    yield value
    value.clear()


def saved(vault, name="device", value="SYNTHETIC-DEVICE-PASSWORD"):
    if not vault.status()["configured"]:
        vault.setup(PASSPHRASE)
    return vault.set(name, value, storage="persistent")["reference"]


def test_preview_and_status_do_not_create_files_or_invoke_os(vault, tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Preview must not access OS secret protection")
    monkeypatch.setattr(storage, "protect_key", forbidden)
    batch = vault.prepare_batch([{"name": "main", "value": "SYNTHETIC-PREVIEW"}])
    assert batch.references["main"].startswith("vault:")
    assert "SYNTHETIC-PREVIEW" not in repr(batch)
    assert vault.status()["state"] == "unconfigured"
    assert not list(tmp_path.iterdir())
    assert vault.list() == []


def test_memory_credentials_keep_their_original_restart_lifetime(vault, tmp_path):
    item = vault.set("temporary", "SYNTHETIC-TEMPORARY")
    assert item["storage"] == "memory"
    assert resolve_reference(item["reference"]) == "SYNTHETIC-TEMPORARY"
    vault.clear()
    replacement = CredentialVault(tmp_path)
    with pytest.raises(RemoteError, match="temporary"):
        resolve_reference(item["reference"])
    assert not list(tmp_path.iterdir())
    replacement.clear()


def test_restart_unlock_recovers_all_passwords_without_plaintext_on_disk(vault, tmp_path):
    main = saved(vault)
    transfer = saved(vault, "transfer", "SYNTHETIC-TRANSFER-PASSWORD")
    before = vault.path.read_bytes()
    assert b"SYNTHETIC" not in before and PASSPHRASE.encode() not in before
    assert "SYNTHETIC" not in json.dumps(vault.list())
    vault.clear()
    reopened = CredentialVault(tmp_path)
    config = {"password_ref": main, "transfer": {"password_ref": transfer}}
    assert reopened.status()["state"] == "locked"
    assert authentication(config)["state"] == "locked"
    with pytest.raises(RemoteError) as blocked:
        resolve_reference(main)
    assert blocked.value.code == "credential_locked"
    with pytest.raises(RemoteError) as wrong:
        reopened.unlock("incorrect synthetic master")
    assert wrong.value.code == "credential_unlock_failed"
    assert reopened.path.read_bytes() == before
    reopened.unlock(PASSPHRASE)
    assert authentication(config)["state"] == "ready"
    assert resolve_reference(main) == "SYNTHETIC-DEVICE-PASSWORD"
    assert resolve_reference(transfer) == "SYNTHETIC-TRANSFER-PASSWORD"
    assert reopened.path.read_bytes() == before
    reopened.clear()


def test_prepare_before_setup_then_batch_commit_and_rollback(vault):
    batch = vault.prepare_batch([{"name": "main", "value": "SYNTHETIC-MAIN"},
                                {"name": "jump", "value": "SYNTHETIC-JUMP"},
                                {"name": "transfer", "value": "SYNTHETIC-TRANSFER"}])
    vault.setup(PASSPHRASE)
    original = vault.path.read_bytes()
    vault.commit_batch(batch)
    for name, reference in batch.references.items():
        assert resolve_reference(reference) == "SYNTHETIC-" + name.upper()
    vault.rollback_batch(batch)
    assert vault.path.read_bytes() == original
    assert vault.list() == []
    assert vault.rollback_batch(batch)["changed"] is False


def test_rotation_is_new_reference_and_failure_preserves_original(vault):
    old = saved(vault, value="SYNTHETIC-OLD")
    before = vault.path.read_bytes()
    batch = vault.prepare_batch([{"name": "device", "value": "SYNTHETIC-NEW"}])
    assert batch.references["device"] != old
    assert vault.path.read_bytes() == before
    vault.commit_batch(batch)
    assert resolve_reference(old) == "SYNTHETIC-OLD"
    assert resolve_reference(batch.references["device"]) == "SYNTHETIC-NEW"
    vault.rollback_batch(batch)
    assert vault.path.read_bytes() == before
    assert resolve_reference(old) == "SYNTHETIC-OLD"
    with pytest.raises(RemoteError) as missing:
        resolve_reference(batch.references["device"])
    assert missing.value.code == "credential_missing"


def test_failed_atomic_write_does_not_activate_candidate_or_leave_plaintext(vault, monkeypatch):
    old = saved(vault, value="SYNTHETIC-OLD")
    before = vault.path.read_bytes()
    batch = vault.prepare_batch([{"name": "device", "value": "SYNTHETIC-NEW"}])
    def failed_replace(*args):
        raise OSError("synthetic failure")
    monkeypatch.setattr(storage.os, "replace", failed_replace)
    with pytest.raises(RemoteError) as failed:
        vault.commit_batch(batch)
    assert failed.value.code == "credential_storage_failed"
    assert vault.path.read_bytes() == before
    assert resolve_reference(old) == "SYNTHETIC-OLD"
    assert len(vault.list()) == 1
    assert not list(vault.path.parent.glob(".vault-*"))


def test_stale_batch_and_rollback_cannot_replace_newer_write(vault):
    saved(vault)
    first = vault.prepare_batch([{"name": "first", "value": "SYNTHETIC-FIRST"}])
    stale = vault.prepare_batch([{"name": "stale", "value": "SYNTHETIC-STALE"}])
    vault.commit_batch(first)
    with pytest.raises(RemoteError) as conflict:
        vault.commit_batch(stale)
    assert conflict.value.code == "credential_conflict"
    saved(vault, "later", "SYNTHETIC-LATER")
    before = vault.path.read_bytes()
    with pytest.raises(RemoteError) as conflict:
        vault.rollback_batch(first)
    assert conflict.value.code == "credential_conflict"
    assert vault.path.read_bytes() == before


def test_external_replacement_is_not_overwritten_by_rollback(vault, tmp_path):
    saved(vault)
    batch = vault.prepare_batch([{"name": "candidate", "value": "SYNTHETIC-CANDIDATE"}])
    vault.commit_batch(batch)
    other = CredentialVault(tmp_path)
    other.unlock(PASSPHRASE)
    saved(other, "elsewhere", "SYNTHETIC-OTHER-WRITER")
    before = other.path.read_bytes()
    with pytest.raises(RemoteError) as conflict:
        vault.rollback_batch(batch)
    assert conflict.value.code == "credential_conflict"
    assert other.path.read_bytes() == before
    other.clear()


def test_rollback_after_lock_does_not_restore_decrypted_values(vault):
    saved(vault)
    batch = vault.prepare_batch([{"name": "candidate", "value": "SYNTHETIC-CANDIDATE"}])
    vault.commit_batch(batch)
    vault.lock()
    vault.rollback_batch(batch)
    assert vault.status()["state"] == "locked"
    assert vault.list() == []


def test_memory_migration_and_exact_reference_removal(vault):
    temporary = vault.set("device", "SYNTHETIC-TEMPORARY")["reference"]
    batch = vault.remember(temporary)
    assert not vault.path.exists()
    vault.setup(PASSPHRASE)
    vault.commit_batch(batch)
    reference = batch.references["device"]
    assert resolve_reference(reference) == resolve_reference(temporary)
    assert vault.delete(reference)["removed"]
    assert resolve_reference(temporary) == "SYNTHETIC-TEMPORARY"
    with pytest.raises(RemoteError):
        resolve_reference(reference)


def test_forgetting_temporary_password_does_not_require_unlocking_vault(vault):
    remembered = saved(vault)
    temporary = vault.set("temporary", "SYNTHETIC-TEMPORARY")["reference"]
    vault.lock()
    assert vault.delete("temporary")["removed"]
    assert vault.status()["state"] == "locked"
    with pytest.raises(RemoteError):
        resolve_reference(temporary)
    vault.unlock(PASSPHRASE)
    assert resolve_reference(remembered) == "SYNTHETIC-DEVICE-PASSWORD"


def test_cross_workspace_migration_rejects_before_resolving(vault, monkeypatch):
    def forbidden(*args):
        raise AssertionError("Must not resolve another workspace")
    monkeypatch.setattr(credentials, "resolve_reference", forbidden)
    with pytest.raises(RemoteError) as invalid:
        vault.prepare_batch([{"name": "device", "reference": "memory:" + "0" * 20 + ":other"}])
    assert invalid.value.code == "invalid_credential"


def test_corrupt_ciphertext_is_preserved_and_cannot_be_reset(vault, tmp_path):
    saved(vault)
    document = json.loads(vault.path.read_bytes())
    ciphertext = bytearray(storage.decode(document["ciphertext"]))
    ciphertext[0] ^= 1
    document["ciphertext"] = storage.encode(ciphertext)
    corrupt = storage.serialize(document)
    vault.path.write_bytes(corrupt)
    vault.clear()
    reopened = CredentialVault(tmp_path)
    with pytest.raises(RemoteError) as invalid:
        reopened.unlock(PASSPHRASE)
    assert invalid.value.code == "credential_store_corrupt"
    assert reopened.status()["state"] == "corrupt"
    with pytest.raises(RemoteError):
        reopened.setup("some different passphrase")
    assert reopened.path.read_bytes() == corrupt
    reopened.clear()


def test_unavailable_protector_does_not_discard_existing_vault(vault, tmp_path, monkeypatch):
    saved(vault)
    before = vault.path.read_bytes()
    def unavailable(*args, **kwargs):
        raise RemoteError("credential_store_unavailable", "Synthetic unavailable protector")
    vault.lock()
    monkeypatch.setattr(storage, "unprotect_key", unavailable)
    with pytest.raises(RemoteError):
        vault.unlock()
    assert vault.status()["state"] == "unavailable"
    assert vault.path.read_bytes() == before


def test_failed_initial_system_protection_exposes_passphrase_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "detect_backend", lambda: {"kind": "wsl_dpapi", "automatic_unlock": True})
    def unavailable(*args, **kwargs):
        raise RemoteError("credential_store_unavailable", "Synthetic unavailable interop")
    monkeypatch.setattr(storage, "_wsl_dpapi", unavailable)
    vault = CredentialVault(tmp_path)
    with pytest.raises(RemoteError):
        vault.setup()
    assert vault.status()["state"] == "unconfigured"
    assert vault.status()["requires_passphrase"] and not vault.status()["automatic_unlock"]
    assert not vault.path.exists()
    vault.setup(PASSPHRASE)
    assert vault.status()["state"] == "ready"
    vault.clear()


def test_authenticated_header_rejects_generation_tampering(vault):
    saved(vault)
    document = json.loads(vault.path.read_bytes())
    document["generation"] = uuid.uuid4().hex
    vault.path.write_bytes(storage.serialize(document))
    vault.lock()
    with pytest.raises(RemoteError) as invalid:
        vault.unlock(PASSPHRASE)
    assert invalid.value.code == "credential_store_corrupt"


def test_explicit_passphrase_overrides_available_system_backend(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "detect_backend", lambda: {"kind": "dpapi", "automatic_unlock": True})
    def forbidden(*args, **kwargs):
        raise AssertionError("Explicit passphrase must not invoke DPAPI")
    monkeypatch.setattr(storage, "_dpapi", forbidden)
    vault = CredentialVault(tmp_path)
    vault.setup(PASSPHRASE)
    assert vault.status()["backend"] == "passphrase"
    vault.clear()


def test_noninteractive_secret_service_search_never_requests_unlock(monkeypatch):
    key = os.urandom(32)
    calls = []
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "synthetic-session")
    def fake_run(args, **kwargs):
        calls.append(args)
        return "[/synthetic]\nlabel = remote-mng credential key\nsecret = " + storage.encode(key) + "\n"
    monkeypatch.setattr(storage, "_run", fake_run)
    result = storage.unprotect_key({"kind": "secret_service", "key_id": uuid.uuid4().hex}, "0" * 20,
                                   {"kind": "secret_service", "executable": "synthetic-secret-tool"})
    assert result == key
    assert calls[0][1] == "search"
    assert "--unlock" not in calls[0] and "lookup" not in calls[0]


def test_secret_service_setup_refuses_locked_collection_without_store(monkeypatch):
    calls = []
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "synthetic-session")
    def fake_run(args, **kwargs):
        calls.append(args)
        return "(<true>,)"
    monkeypatch.setattr(storage, "_run", fake_run)
    with pytest.raises(RemoteError) as locked:
        storage.protect_key(os.urandom(32), "0" * 20,
                            {"kind": "secret_service", "executable": "synthetic-secret-tool", "gdbus": "synthetic-gdbus"})
    assert locked.value.code == "credential_locked"
    assert len(calls) == 1 and "store" not in calls[0]


def test_wsl_bridge_secret_only_enters_stdin_not_argv(monkeypatch):
    key = os.urandom(32)
    captured = {}
    def fake_run(args, **kwargs):
        captured.update(args=args, **kwargs)
        return storage.encode(b"synthetic-protected-key")
    monkeypatch.setattr(storage, "_run", fake_run)
    storage.protect_key(key, "0" * 20, {"kind": "wsl_dpapi", "executable": "synthetic-powershell.exe"})
    assert storage.encode(key) not in " ".join(captured["args"])
    assert json.loads(captured["data"])["data"] == storage.encode(key)
    assert "-NonInteractive" in captured["args"] and "-EncodedCommand" in captured["args"]
    assert "-WindowStyle" not in captured["args"]


def test_subprocess_localized_nonsecret_output_and_strict_key_output(monkeypatch):
    observed = []
    def result(*args, **kwargs):
        observed.append(kwargs)
        return SimpleNamespace(returncode=0, stdout=b"\xb3\xc9\xb9\xa6", stderr=b"")
    monkeypatch.setattr(storage.subprocess, "run", result)
    assert storage._run(["synthetic-icacls"], output="ignore") == ""
    with pytest.raises(RemoteError):
        storage._run(["synthetic-key-protector"], output="ascii")
    assert all(0 < call["timeout"] <= 10 for call in observed)
    assert all("text" not in call for call in observed)


@pytest.mark.skipif(os.name != "nt", reason="Native Windows DPAPI")
def test_native_dpapi_restart_in_temporary_directory(tmp_path):
    vault = CredentialVault(tmp_path)
    vault.setup()
    secret = "SYNTHETIC-" + uuid.uuid4().hex
    reference = vault.set("synthetic", secret, storage="persistent")["reference"]
    assert secret.encode() not in vault.path.read_bytes()
    vault.clear()
    reopened = CredentialVault(tmp_path)
    assert reopened.status()["state"] == "ready"
    assert resolve_reference(reference) == secret
    reopened.delete(reference)
    reopened.clear()


@pytest.mark.skipif(os.name == "nt", reason="POSIX private-mode checks")
def test_world_readable_vault_is_rejected_and_unchanged(vault, tmp_path):
    saved(vault)
    vault.clear()
    path = tmp_path / "credentials/vault.json"
    before = path.read_bytes()
    path.chmod(0o644)
    reopened = CredentialVault(tmp_path)
    assert reopened.status()["state"] == "unavailable"
    assert reopened.status()["error_code"] == "credential_store_permissions"
    assert path.read_bytes() == before
    reopened.clear()

"""Device edits publish encrypted credentials and references as one operation."""
import json

import pytest

from remote_mng.core import Manager
from remote_mng.credentials import authentication, resolve_reference
from remote_mng.errors import RemoteError
from remote_mng.config import ensure_config_compatible


PASSPHRASE = "isolated-vault-passphrase-for-tests"


@pytest.fixture
async def manager(tmp_path):
    instance = Manager(tmp_path / "state")
    try:
        yield instance
    finally:
        await instance.close()


def admin(manager):
    return manager.console.administration


def revision(manager):
    return manager.config._revision(manager.config.read())


async def save(manager, **values):
    return await admin(manager).call("target.save", {
        "name": "lab", "mode": "create", "config": {"host": "device.invalid"},
        "expected_revision": revision(manager), "dry_run": False,
        "remember_password": True, **values})


async def test_preview_does_not_create_vault_and_restart_needs_one_unlock(tmp_path):
    manager = Manager(tmp_path / "state")
    try:
        secret = "SYNTHETIC_SAVED_PASSWORD_ONLY"
        preview = await save(manager, password=secret, dry_run=True)
        assert preview["credential_storage"] == "persistent"
        assert not (manager.config.home / "credentials" / "vault.json").exists()
        assert secret not in json.dumps(preview)
        await admin(manager).call("vault.setup", {"passphrase": PASSPHRASE})
        saved = await save(manager, password=secret)
        reference = saved["config"]["password_ref"]
        assert reference.startswith("vault:")
        assert resolve_reference(reference) == secret
        assert secret not in json.dumps(await admin(manager).call("state"))
        assert secret not in json.dumps(await admin(manager).call("config.export"))
        for path in manager.config.home.rglob("*"):
            if path.is_file():
                assert secret.encode() not in path.read_bytes(), path.name
                assert PASSPHRASE.encode() not in path.read_bytes(), path.name
        await manager.close()
        manager = Manager(tmp_path / "state")
        assert authentication(manager.config.target("lab"))["state"] == "locked"
        with pytest.raises(RemoteError) as locked:
            resolve_reference(reference)
        assert locked.value.code == "credential_locked"
        await admin(manager).call("vault.unlock", {"passphrase": PASSPHRASE})
        assert authentication(manager.config.target("lab"))["state"] == "ready"
        assert resolve_reference(reference) == secret
    finally:
        await manager.close()


async def test_persistent_primary_jump_and_transfer_rotation_rolls_back_with_config_failure(manager, monkeypatch):
    await admin(manager).call("vault.setup", {"passphrase": PASSPHRASE})
    cfg = {"host": "device.invalid", "jump": {"host": "jump.invalid"},
           "transfer": {"host": "files.invalid"}}
    saved = await save(manager, config=cfg, password="old-primary",
                       connection_passwords={"jump": "old-jump", "transfer": "old-transfer"})
    cfg = saved["config"]
    refs = [cfg["password_ref"], cfg["jump"]["password_ref"], cfg["transfer"]["password_ref"]]
    original_vault = (manager.config.home / "credentials" / "vault.json").read_bytes()
    original_config = manager.config.path.read_bytes()
    import remote_mng.administration as administration_module
    actual_write = administration_module.atomic_json

    def reject_config(path, value):
        if path == manager.config.path:
            raise OSError("synthetic config-write failure")
        return actual_write(path, value)

    monkeypatch.setattr(administration_module, "atomic_json", reject_config)
    with pytest.raises(OSError):
        await save(manager, mode="replace", config=cfg, password="new-primary",
                   connection_passwords={"jump": "new-jump", "transfer": "new-transfer"})
    assert manager.config.path.read_bytes() == original_config
    assert (manager.config.home / "credentials" / "vault.json").read_bytes() == original_vault
    assert [resolve_reference(ref) for ref in refs] == ["old-primary", "old-jump", "old-transfer"]


async def test_conflict_and_cancelled_preview_do_not_change_saved_password(manager):
    await admin(manager).call("vault.setup", {"passphrase": PASSPHRASE})
    saved = await save(manager, password="original-secret")
    vault = manager.config.home / "credentials" / "vault.json"
    original = vault.read_bytes()
    await save(manager, mode="replace", config=saved["config"], password="not-committed", dry_run=True)
    with pytest.raises(RemoteError) as conflict:
        await save(manager, mode="replace", config=saved["config"], password="not-committed",
                   expected_revision="stale")
    assert conflict.value.code == "config_conflict"
    assert vault.read_bytes() == original
    assert resolve_reference(saved["config"]["password_ref"]) == "original-secret"


async def test_password_only_repair_keeps_endpoint_fields_and_migrates_live_legacy_password(manager):
    cfg = {"host": "device.invalid", "username": "developer", "encoding": "gbk",
           "jump": {"host": "jump.invalid"}, "transfer": {"host": "files.invalid"}}
    initial = await save(manager, config=cfg, password="available-legacy-password",
                         connection_passwords={"jump": "legacy-jump", "transfer": "legacy-file"},
                         remember_password=False)
    await admin(manager).call("vault.setup", {"passphrase": PASSPHRASE})
    result = await admin(manager).call("target.password.save", {
        "name": "lab", "remember_password": True, "dry_run": False,
        "expected_credential_revision": (await admin(manager).state())["credential_revision"],
        "expected_revision": revision(manager)})
    changed = result["config"]
    assert changed["password_ref"].startswith("vault:")
    assert resolve_reference(changed["password_ref"]) == "available-legacy-password"
    assert {k: v for k, v in changed.items() if k != "password_ref"} == {
        k: v for k, v in initial["config"].items() if k != "password_ref"}


async def test_credential_replacement_during_first_vault_setup_stops_before_commit(manager, monkeypatch):
    vault = admin(manager).vault
    initial = await save(manager, password="temporary-before", remember_password=False)
    ref = initial["config"]["password_ref"]
    params = {"name": "lab", "remember_password": True, "expected_revision": revision(manager)}
    preview = await admin(manager).call("target.password.save", params)

    def replace_during_setup():
        vault.set(ref.split(":")[-1], "temporary-after")
        return None

    monkeypatch.setattr(vault, "status", lambda: {"configured": False, "automatic_unlock": True})
    monkeypatch.setattr(vault, "prepare_setup", replace_during_setup)
    with pytest.raises(RemoteError) as stale:
        await manager.console.call("target.password.save", {
            **params, "expected_target_generation": preview["target_generation"],
            "expected_target_config_fingerprint": preview["target_config_fingerprint"],
            "expected_credential_revision": preview["credential_revision"], "dry_run": False,
            "request_id": "first-remember"})
    assert stale.value.code == "config_conflict"
    assert not vault.path.exists()
    assert resolve_reference(ref) == "temporary-after"
    assert revision(manager) == initial["revision"]
    receipt = await manager.console.call("target.password.status", {"name": "lab", "request_id": "first-remember"})
    assert receipt["state"] == "not_found"


async def test_locked_vault_does_not_prevent_unrelated_device_edit(manager):
    await admin(manager).call("vault.setup", {"passphrase": PASSPHRASE})
    initial = await save(manager, password="keep-this-saved-password")
    await admin(manager).call("vault.lock")
    changed = {**initial["config"], "connect_timeout": 25}
    result = await save(manager, mode="replace", config=changed)
    assert not result["password_updated"]
    assert manager.config.target("lab")["connect_timeout"] == 25
    await admin(manager).call("vault.unlock", {"passphrase": PASSPHRASE})
    assert resolve_reference(result["config"]["password_ref"]) == "keep-this-saved-password"


async def test_expired_temporary_passwords_do_not_block_unrelated_device_edit(tmp_path):
    manager = Manager(tmp_path / "state")
    try:
        initial = await save(manager, password="temporary-primary", remember_password=False,
                             config={"host": "device.invalid", "jump": {"host": "jump.invalid"},
                                     "transfer": {"host": "files.invalid"}},
                             connection_passwords={"jump": "temporary-jump", "transfer": "temporary-transfer"})
        await manager.close()
        manager = Manager(tmp_path / "state")
        changed = {**initial["config"], "connect_timeout": 25}
        preview = await save(manager, mode="replace", config=changed, dry_run=True)
        assert not preview["password_updated"]
        result = await save(manager, mode="replace", config=changed)
        assert result["config"] == changed and not result["password_updated"]
        assert authentication(result["config"])["state"] == "missing"
        assert not admin(manager).vault.path.exists()
        original = manager.config.path.read_bytes()
        with pytest.raises(RemoteError) as expired:
            await admin(manager).call("target.password.save", {
                "name": "lab", "remember_password": True, "expected_revision": revision(manager), "dry_run": False})
        assert expired.value.code == "credential_missing"
        assert "enter the device password" in expired.value.message
        assert manager.config.path.read_bytes() == original
        assert not admin(manager).vault.path.exists()
    finally:
        await manager.close()


def login_nodes(config):
    return config.get("login_steps") or config["login_flow"]["steps"]


@pytest.mark.parametrize("mode", ["login_steps", "login_flow"])
async def test_shared_reference_rotation_is_scoped_to_each_endpoint(manager, mode):
    reference = admin(manager).vault.set("previously-shared-password", "old-shared-password")["reference"]
    unrelated = admin(manager).vault.set("unrelated-input", "unrelated-input-value")["reference"]
    def login():
        if mode == "login_steps":
            return {mode: [{"expect": "Password:", "send_ref": reference},
                           {"expect": "Other input:", "send_ref": unrelated}]}
        return {mode: {"start": "password", "steps": [
            {"id": "password", "expect": "Password:", "send_ref": reference, "next": "other"},
            {"id": "other", "expect": "Other input:", "send_ref": unrelated, "next": "ready"},
            {"id": "ready", "expect": "Ready", "finish": True}]}}
    config = {"protocol": "telnet", "host": "device.invalid", "password_ref": reference, **login(),
              "transfer": {"host": "files.invalid", "password_ref": reference, **login()}}
    manager.config.put("lab", config)
    await admin(manager).call("vault.setup", {"passphrase": PASSPHRASE})
    result = await save(manager, mode="replace", config=config, password="new-primary",
                        connection_passwords={"transfer": "new-transfer"})
    changed = result["config"]
    assert changed["password_ref"] != changed["transfer"]["password_ref"]
    for endpoint, expected in [(changed, "new-primary"), (changed["transfer"], "new-transfer")]:
        assert login_nodes(endpoint)[0]["send_ref"] == endpoint["password_ref"]
        assert resolve_reference(endpoint["password_ref"]) == expected
        assert login_nodes(endpoint)[1]["send_ref"] == unrelated
    assert resolve_reference(reference) == "old-shared-password"


async def test_quick_primary_repair_preserves_nested_endpoint_login_inputs(manager):
    reference = admin(manager).vault.set("shared", "original")["reference"]
    config = {"host": "device.invalid", "password_ref": reference,
              "login_steps": [{"expect": "Password:", "send_ref": reference}],
              "jump": {"host": "jump.invalid", "password_ref": reference},
              "transfer": {"host": "files.invalid", "password_ref": reference,
                           "login_steps": [{"expect": "File password:", "send_ref": reference}]}}
    manager.config.put("lab", config)
    await admin(manager).call("vault.setup", {"passphrase": PASSPHRASE})
    result = await admin(manager).call("target.password.save", {
        "name": "lab", "password": "replacement", "remember_password": True,
        "expected_revision": revision(manager), "dry_run": False})
    changed = result["config"]
    assert changed["login_steps"][0]["send_ref"] == changed["password_ref"]
    assert changed["jump"] == config["jump"]
    assert changed["transfer"] == config["transfer"]
    assert resolve_reference(reference) == "original"


@pytest.mark.parametrize("mode", ["login_steps", "login_flow"])
async def test_quick_telnet_password_repair_replaces_matching_environment_input(manager, mode):
    if mode == "login_steps":
        login = {mode: [{"expect": "Password:", "send_env": "OLD_DEVICE_PASSWORD"},
                        {"expect": "Other input:", "send_env": "OTHER_LOGIN_INPUT"}]}
    else:
        login = {mode: {"start": "password", "steps": [
            {"id": "password", "expect": "Password:", "send_env": "OLD_DEVICE_PASSWORD", "next": "other"},
            {"id": "other", "expect": "Other input:", "send_env": "OTHER_LOGIN_INPUT", "next": "ready"},
            {"id": "ready", "expect": "Ready", "finish": True}]}}
    manager.config.put("lab", {"protocol": "telnet", "host": "device.invalid",
                               "password_env": "OLD_DEVICE_PASSWORD", **login})
    await admin(manager).call("vault.setup", {"passphrase": PASSPHRASE})
    result = await admin(manager).call("target.password.save", {
        "name": "lab", "password": "new-device-password", "remember_password": True,
        "expected_revision": revision(manager), "dry_run": False})
    changed = result["config"]
    assert "password_env" not in changed
    assert login_nodes(changed)[0]["send_ref"] == changed["password_ref"]
    assert "send_env" not in login_nodes(changed)[0]
    assert login_nodes(changed)[1]["send_env"] == "OTHER_LOGIN_INPUT"


@pytest.mark.parametrize("marker", ["device-lifecycle.json", "credentials/vault.json"])
def test_legacy_downgrade_is_rejected_without_changing_state(tmp_path, marker):
    path = tmp_path / marker
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"format":1}', encoding="utf-8")
    original = path.read_bytes()
    with pytest.raises(RemoteError) as error:
        ensure_config_compatible(tmp_path, "0.9.5")
    assert error.value.code == "config_version_incompatible"
    assert path.read_bytes() == original
    ensure_config_compatible(tmp_path, "0.10.0")


def test_imported_vault_reference_also_blocks_legacy_version(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"targets": {"lab": {
        "host": "device.invalid", "password_ref": "vault:" + "a" * 20 + ":" + "b" * 32}}}), encoding="utf-8")
    with pytest.raises(RemoteError) as error:
        ensure_config_compatible(tmp_path, "0.9.5")
    assert error.value.details["minimum_version"] == "0.10.0"

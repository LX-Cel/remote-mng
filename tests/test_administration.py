"""Console configuration journeys over isolated state and loopback protocols."""
# ruff: noqa: F811 -- pytest imports the protocol fixtures by name.
import copy
import json
from pathlib import Path
from unittest.mock import AsyncMock

import asyncssh
import pytest
import pytest_asyncio

from remote_mng.core import Manager
from remote_mng.credentials import resolve as resolve_credential, resolve_reference
from remote_mng.errors import RemoteError
from remote_mng.redact import Redactor, target_secrets
from remote_mng.transports import open_terminal
from test_transports import TestSSHServer, ssh_target, telnet_target  # noqa: F401


@pytest_asyncio.fixture
async def administration(tmp_path):
    manager = Manager(tmp_path / "state")
    yield manager.console.administration
    await manager.close()


def revision(admin):
    return admin.config._revision(admin.config.read())


async def mutate(admin, action, **params):
    return await admin.call(action, {"expected_revision": revision(admin), "dry_run": False, **params})


async def test_saving_another_target_keeps_the_current_session_binding(administration):
    admin = administration
    admin.config.put("board", {"host": "board.invalid"})
    original = admin.manager.target_check_binding("board")
    await mutate(admin, "target.save", name="spare", mode="create", config={"host": "spare.invalid"})
    assert admin.manager.target_check_binding("board") == original
    await mutate(admin, "target.save", name="board", mode="replace", config={"host": "changed.invalid"})
    with pytest.raises(RemoteError) as changed:
        admin.manager.target_check_binding("board", original["target_generation"], original["target_config_fingerprint"])
    assert changed.value.code == "target_binding_changed"


async def test_target_create_preview_conflict_and_no_overwrite(administration):
    admin = administration
    params = {"name": "lab", "config": {"host": "lab.invalid"}, "expected_revision": revision(admin)}
    preview = await admin.call("target.create", params)
    assert preview["dry_run"] and preview["diff"]
    assert admin.config.read()["targets"] == {}
    applied = await admin.call("target.create", {**params, "dry_run": False})
    assert applied["config"]["port"] == 22
    with pytest.raises(RemoteError, match="changed") as conflict:
        await admin.call("target.create", {**params, "dry_run": False})
    assert conflict.value.code == "config_conflict"
    with pytest.raises(RemoteError) as exists:
        await mutate(admin, "target.create", name="lab", config={"host": "other.invalid"})
    assert exists.value.code == "target_exists"
    assert admin.config.target("lab")["host"] == "lab.invalid"
    assert len(admin.backups()) == 1


async def test_profile_validation_crud_and_backups(administration):
    admin = administration
    await mutate(admin, "profile.create", name="test-ui", config={"enter": "test-ui", "prompt": "TI> $", "exit": "quit", "timeout": 10})
    before = await admin.call("profile.get", {"name": "test-ui"})
    with pytest.raises(RemoteError) as invalid:
        await mutate(admin, "profile.patch", name="test-ui", patch={"prompt": "["})
    assert invalid.value.code == "invalid_profile"
    assert (await admin.call("profile.get", {"name": "test-ui"}))["revision"] == before["revision"]
    await mutate(admin, "profile.patch", name="test-ui", patch={"timeout": 20})
    assert admin.config.profile("test-ui")["timeout"] == 20
    await mutate(admin, "profile.delete", name="test-ui")
    assert not admin.config.read()["profiles"]
    assert len(admin.backups()) == 3


async def test_settings_apply_to_log_rotation_without_environment_mutation(administration):
    admin = administration
    await mutate(admin, "settings.patch", patch={"local_log_max_bytes": 4096, "default_timeout": 20})
    record = admin.manager.store.put({"id": "bounded", "kind": "exec", "state": "succeeded"})
    admin.manager.store.append(record["id"], "a" * 9000)
    page = admin.manager.store.read("bounded")
    assert page["base_offset"] > 0 and len(page["data"]) <= 4096
    assert (await admin.call("state"))["settings"]["default_timeout"] == 20
    with pytest.raises(RemoteError):
        await mutate(admin, "settings.patch", patch={"unknown": True})


async def test_memory_credentials_transport_redaction_export_and_restart(administration):
    admin = administration
    value = "never-write-this-password"
    credential = await admin.call("credential.set", {"name": "lab-password", "value": value})
    await mutate(admin, "target.create", name="lab", config={"host": "lab.invalid", "password_ref": credential["reference"]})
    target = admin.config.target("lab")
    assert resolve_credential(target, "password_env") == value
    assert Redactor(target_secrets(target)).clean("echo: " + value) == "echo: [REDACTED]"
    assert (await admin.call("target.get", {"name": "lab"}))["authentication"]["state"] == "ready"
    exported = await admin.call("config.export")
    assert value not in json.dumps(exported)
    assert value not in admin.config.path.read_text(encoding="utf-8")
    assert value not in json.dumps(admin.manager.store.list())
    admin.vault.clear()
    assert (await admin.call("target.get", {"name": "lab"}))["authentication"]["state"] == "missing"
    with pytest.raises(RemoteError) as missing:
        resolve_reference(credential["reference"])
    assert missing.value.code == "credential_missing"
    restored = await admin.call("credential.set", {"name": "lab-password", "value": value})
    assert restored["reference"] == credential["reference"]


async def test_inline_device_password_preview_and_save_are_one_reviewed_change(administration):
    admin = administration
    password = "inline-password-never-persist"
    params = {"name": "开发板", "mode": "create", "config": {"host": "lab.invalid", "password_env": "OLD_PASSWORD"},
              "password": password, "expected_revision": revision(admin)}
    preview = await admin.call("target.save", params)
    reference = preview["config"]["password_ref"]
    assert preview["dry_run"] and preview["password_updated"] is False
    assert "password_env" not in preview["config"]
    assert admin.vault.list() == [] and admin.config.read()["targets"] == {}
    with pytest.raises(RemoteError):
        resolve_reference(reference)
    assert password not in json.dumps(preview)
    saved = await admin.call("target.save", {**params, "dry_run": False})
    assert saved["password_updated"] and saved["credential_expires"] == "manager_restart"
    binding = admin.manager.target_check_binding("开发板")
    assert {key: saved[key] for key in binding} == binding
    assert resolve_reference(reference) == password
    assert admin.config.target("开发板")["password_ref"] == reference
    assert password not in admin.config.path.read_text(encoding="utf-8")
    assert password not in json.dumps(await admin.call("config.export"))
    assert password not in json.dumps(admin.manager.store.list())
    for backup in admin.backups():
        assert password not in (admin.config.home / "config-backups" / backup["name"]).read_text(encoding="utf-8")


async def test_inline_password_rotation_preview_conflict_and_write_error_keep_old_secret(administration, monkeypatch):
    admin = administration
    first = await mutate(admin, "target.save", name="lab", mode="create", config={"host": "lab.invalid"}, password="old-password")
    reference = first["config"]["password_ref"]
    params = {"name": "lab", "mode": "replace", "config": {**first["config"], "encoding": "ascii"},
              "password": "new-password", "expected_revision": revision(admin)}
    await admin.call("target.save", params)
    assert resolve_reference(reference) == "old-password"
    with pytest.raises(RemoteError) as conflict:
        await admin.call("target.save", {**params, "expected_revision": "stale", "dry_run": False})
    assert conflict.value.code == "config_conflict"
    assert resolve_reference(reference) == "old-password"
    from remote_mng import administration as module
    original = module.atomic_json
    def failed_write(path, document):
        if path == admin.config.path:
            raise OSError("simulated disk failure")
        return original(path, document)
    monkeypatch.setattr(module, "atomic_json", failed_write)
    with pytest.raises(OSError):
        await admin.call("target.save", {**params, "dry_run": False})
    assert resolve_reference(reference) == "old-password"
    assert admin.config.target("lab")["encoding"] == "utf-8"


async def test_inline_password_reentry_and_unchanged_form_preserve_reference(administration):
    admin = administration
    first = await mutate(admin, "target.save", name="lab", mode="create", config={"host": "lab.invalid"}, password="first")
    config = first["config"]
    reference = config["password_ref"]
    saved = await mutate(admin, "target.save", name="lab", mode="replace", config={**config, "encoding": "ascii"})
    assert saved["password_updated"] is False and resolve_reference(reference) == "first"
    admin.vault.clear()
    assert admin.get_target("lab")["authentication"]["state"] == "missing"
    saved = await mutate(admin, "target.save", name="lab", mode="replace", config=saved["config"], password="second")
    assert saved["diff"] == [] and saved["password_updated"]
    assert saved["config"]["password_ref"] == reference
    assert resolve_reference(reference) == "second"
    assert admin.get_target("lab")["authentication"]["state"] == "ready"
    assert admin.manager.store.list("console_audit")[-1]["action"] == "target.save"


async def test_inline_device_save_preserves_identity_guard_and_does_not_overwrite_existing(administration):
    admin = administration
    first = await mutate(admin, "target.save", name="lab", mode="create", config={"host": "lab.invalid"}, password="original")
    reference = first["config"]["password_ref"]
    with pytest.raises(RemoteError) as exists:
        await mutate(admin, "target.save", name="lab", mode="create", config={"host": "other.invalid"}, password="replacement")
    assert exists.value.code == "target_exists"
    admin.manager.store.put({"id": "durable", "kind": "job_reference", "target": "lab", "job_id": "remote1", "state": "succeeded"})
    generation = admin.manager.lifecycle.current("lab")
    # Credential repair does not change the original target binding.
    changed = await mutate(admin, "target.save", name="lab", mode="replace", config=first["config"], password="replacement")
    assert changed["password_updated"] and resolve_reference(reference) == "replacement"
    assert admin.manager.lifecycle.current("lab") == generation
    # Finished history no longer blocks editing the connection identity.
    await mutate(admin, "target.save", name="lab", mode="replace", config={"host": "other.invalid"}, password="replacement")
    assert admin.config.target("lab")["host"] == "other.invalid"
    with pytest.raises(RemoteError) as guarded:
        await admin.manager.job_status("lab", "remote1")
    assert guarded.value.code == "target_binding_changed"
    assert admin.manager.store.get("durable")["target_generation"] == generation



@pytest.mark.parametrize("password", ["", None, 123, "contains\x00nul", "x" * 65537],
                         ids=["empty", "null", "number", "nul", "oversize"])
async def test_inline_password_validation_never_changes_config_or_vault(administration, password):
    admin = administration
    before = revision(admin)
    with pytest.raises(RemoteError) as invalid:
        await admin.call("target.save", {"name": "lab", "mode": "create", "config": {"host": "lab.invalid"},
                         "password": password, "expected_revision": before, "dry_run": False})
    assert invalid.value.code == "invalid_credential"
    assert revision(admin) == before and admin.vault.list() == []


async def test_inline_telnet_password_populates_structured_login_and_redacts_echo(administration, telnet_target):
    admin = administration
    config = copy.deepcopy(telnet_target)
    config.pop("password_env", None)
    config["login_steps"][1] = {"expect": "Password: ", "send_ref": "__device_password__"}
    result = await mutate(admin, "target.save", name="terminal", mode="create", config=config, password="inline-telnet-secret")
    saved = result["config"]
    assert saved["login_steps"][1]["send_ref"] == saved["password_ref"]
    terminal = await open_terminal(saved)
    try:
        assert "inline-telnet-secret" not in terminal.initial_output
        assert "[REDACTED]" in terminal.initial_output
    finally:
        await terminal.close()


async def test_inline_password_rebinds_advanced_login_flow_without_changing_route(administration):
    admin = administration
    reference = "memory:1234567890abcdef1234:old"
    flow = {"start": "password", "steps": [
        {"id": "password", "expect": "custom password:", "send_ref": reference, "next": "ready"},
        {"id": "ready", "expect": "ready>", "finish": True}]}
    first = await mutate(admin, "target.save", name="lab", mode="create",
        config={"protocol": "telnet", "host": "lab.invalid", "password_ref": reference, "login_flow": flow})
    config = first["config"]
    config["login_flow"]["steps"][0]["send_ref"] = "__device_password__"
    saved = await mutate(admin, "target.save", name="lab", mode="replace", config=config, password="replacement")
    expected = copy.deepcopy(flow)
    expected["steps"][0]["send_ref"] = saved["config"]["password_ref"]
    assert saved["config"]["login_flow"] == expected
    assert resolve_reference(saved["config"]["password_ref"]) == "replacement"


async def test_inline_ssh_password_authenticates_against_loopback(administration, tmp_path):
    password = "ssh-inline-test-password"
    class PasswordServer(asyncssh.SSHServer):
        def begin_auth(self, username):
            return True
        def password_auth_supported(self):
            return True
        def validate_password(self, username, supplied):
            return username == "tester" and supplied == password
    async def process_handler(process):
        process.stdout.write("authenticated> ")
        await process.stdin.read()
        process.exit(0)
    key = asyncssh.generate_private_key("ssh-ed25519")
    server = await asyncssh.create_server(PasswordServer, "127.0.0.1", 0,
        server_host_keys=[key], process_factory=process_handler)
    hosts = tmp_path / "hosts"
    hosts.write_text(f"[127.0.0.1]:{server.get_port()} {key.export_public_key().decode()}", encoding="utf-8")
    try:
        result = await mutate(administration, "target.save", name="ssh", mode="create", password=password,
            config={"host": "127.0.0.1", "port": server.get_port(), "username": "tester",
                    "known_hosts": str(hosts), "ssh_config": [], "client_keys": [], "connect_timeout": 3})
        terminal = await open_terminal(result["config"])
        await terminal.close()
    finally:
        server.close()
        await server.wait_closed()


async def test_telnet_login_with_temporary_reference_redacts_fragmented_echo(administration, telnet_target):
    admin = administration
    credential = await admin.call("credential.set", {"name": "terminal-password", "value": "secret-memory-login"})
    cfg = copy.deepcopy(telnet_target)
    cfg["login_steps"][1] = {"expect": "Password: ", "send_ref": credential["reference"]}
    await mutate(admin, "target.create", name="terminal", config=cfg)
    terminal = await open_terminal(admin.config.target("terminal"))
    try:
        assert "secret-memory-login" not in terminal.initial_output
        assert "[REDACTED]" in terminal.initial_output
    finally:
        await terminal.close()


async def test_import_restore_requires_review_and_preserves_advanced_fields(administration):
    admin = administration
    await mutate(admin, "target.create", name="lab", config={"host": "lab.invalid", "encoding": "gbk", "rows": 40})
    export = await admin.call("config.export")
    await mutate(admin, "target.patch", name="lab", patch={"encoding": "utf-8"})
    old_revision = revision(admin)
    preview = await admin.call("config.import", {"config": export, "expected_revision": old_revision})
    assert preview["dry_run"]
    assert admin.config.target("lab")["encoding"] == "utf-8"
    await admin.call("config.import", {"config": export, "expected_revision": old_revision, "dry_run": False})
    assert admin.config.target("lab")["encoding"] == "gbk"
    assert admin.config.target("lab")["rows"] == 40
    # Restoring a listed backup is also a revision-checked preview transaction.
    restore = await admin.call("config.restore", {"backup": admin.backups()[0]["name"], "expected_revision": revision(admin)})
    assert restore["dry_run"] and restore["diff"]
    with pytest.raises(RemoteError):
        await admin.call("config.restore", {"backup": "../config.json", "expected_revision": revision(admin)})
    with pytest.raises(RemoteError):
        await mutate(admin, "config.import", config={"targets": {}, "password": "plain"})


async def test_identity_guard_covers_cli_import_and_history(administration):
    admin = administration
    await mutate(admin, "target.create", name="lab", config={"host": "lab.invalid"})
    admin.manager.store.put({"id": "durable", "kind": "job_reference", "target": "lab", "job_id": "remote1", "state": "succeeded"})
    generation = admin.manager.lifecycle.current("lab")
    await mutate(admin, "target.patch", name="lab", patch={"connect_timeout": 25})
    assert admin.manager.lifecycle.current("lab") == generation
    admin.config.patch("lab", {"host": "other.invalid"}, revision(admin), False)
    admin.config.put("lab", {"host": "third.invalid"})
    document = await admin.call("config.export")
    document["config"]["targets"]["lab"]["host"] = "fourth.invalid"
    await mutate(admin, "config.import", config=document)
    admin.config.remove("lab")
    admin.config.put("lab", {"host": "lab.invalid"})
    assert admin.manager.lifecycle.current("lab") != generation
    with pytest.raises(RemoteError) as bound:
        await admin.manager.job_status("lab", "remote1")
    assert bound.value.code == "target_binding_changed"
    assert admin.manager.store.get("durable")["state"] == "succeeded"


async def test_opening_session_identity_guard(administration):
    admin = administration
    await mutate(admin, "target.create", name="lab", config={"host": "lab.invalid"})
    admin.manager.opening = 1
    admin.manager.opening_targets["lab"] = 1
    try:
        with pytest.raises(RemoteError) as active:
            await mutate(admin, "target.patch", name="lab", patch={"host": "new.invalid"})
        assert active.value.code == "target_in_use"
    finally:
        admin.manager.opening = 0
        admin.manager.opening_targets.clear()


async def test_hostkey_probe_requires_independent_confirmation_and_can_connect(administration, ssh_target, tmp_path):
    admin = administration
    target, _ = ssh_target
    original_known = target["known_hosts"]
    await mutate(admin, "target.create", name="lab", config={**target, "known_hosts": str(tmp_path / "missing")})
    probe = await admin.call("hostkey.probe", {"name": "lab"})
    assert probe["fingerprint"].startswith("SHA256:") and not probe["trusted"]
    params = {"probe_id": probe["probe_id"], "fingerprint": probe["fingerprint"], "expected_revision": revision(admin)}
    with pytest.raises(RemoteError) as confirmation:
        await admin.call("hostkey.trust", params)
    assert confirmation.value.code == "host_key_confirmation_required"
    preview = await admin.call("hostkey.trust", {**params, "confirmed": True})
    assert preview["dry_run"] and not (admin.config.home / "known-hosts").exists()
    accepted = await admin.call("hostkey.trust", {**params, "confirmed": True, "dry_run": False})
    assert accepted["trusted"]
    assert target["known_hosts"] == original_known
    result = await admin.manager.target_check("lab")
    assert result["connected"]


async def test_verified_identity_survives_equivalent_add_and_agent_save(administration, ssh_target, tmp_path):
    admin = administration
    target, _ = ssh_target
    config = {k: v for k, v in target.items() if k != "known_hosts"}
    await mutate(admin, "target.create", name="lab", config={**config, "known_hosts": str(tmp_path / "unknown")})
    first = await admin.call("hostkey.probe", {"name": "lab"})
    assert first["identity_state"] == "unknown"
    await mutate(admin, "hostkey.trust", probe_id=first["probe_id"], fingerprint=first["fingerprint"], confirmed=True)
    saved = await admin.call("target.get", {"name": "lab"})
    for method in ("target.put", "target.save"):
        if method == "target.put":
            await admin.manager.dispatch(method, {"name": "lab", "config": config})
        else:
            await mutate(admin, method, name="lab", config={**config, "connect_timeout": 7}, mode="replace")
        latest = await admin.call("target.get", {"name": "lab"})
        assert latest["target_generation"] == saved["target_generation"]
        assert latest["config"].get("known_hosts") == saved["config"]["known_hosts"]
        assert (await admin.manager.target_check("lab"))["connected"]
    await admin.manager.dispatch("target.put", {"name": "lab", "config": {**config, "port": 1}})
    assert "known_hosts" not in (await admin.call("target.get", {"name": "lab"}))["config"]


@pytest.mark.parametrize("known_by", ["localhost", "127.0.0.1"])
async def test_direct_probe_recognizes_dns_host_or_connected_peer_and_revocations(administration, ssh_target, known_by):
    admin = administration
    target, _ = ssh_target
    hosts = Path(target["known_hosts"])
    line = hosts.read_text(encoding="utf-8").replace("127.0.0.1", known_by)
    hosts.write_text(line, encoding="utf-8")
    admin.config.put("lab", {**target, "host": "localhost"})
    match = await admin.call("hostkey.probe", {"name": "lab"})
    assert match["trusted"] and match["identity_state"] == "verified"
    hosts.write_text("@revoked " + line, encoding="utf-8")
    rejected = await admin.call("hostkey.probe", {"name": "lab"})
    assert not rejected["trusted"] and rejected["identity_state"] == "revoked"
    with pytest.raises(RemoteError) as blocked:
        await mutate(admin, "hostkey.trust", probe_id=rejected["probe_id"], fingerprint=rejected["fingerprint"],
                     confirmed=True, replace=True)
    assert blocked.value.code == "host_key_revoked"


async def test_probe_reports_known_and_revoked_without_creating_trust(administration, ssh_target):
    admin = administration
    target, _ = ssh_target
    admin.config.put("lab", target)
    known = Path(target["known_hosts"])
    original = known.read_bytes()
    match = await admin.call("hostkey.probe", {"name": "lab"})
    assert match["trusted"] and match["identity_state"] == "verified"
    assert match["verification"] == "already_verified"
    assert known.read_bytes() == original
    known.write_bytes(original + b"@revoked " + original)
    revoked = await admin.call("hostkey.probe", {"name": "lab"})
    assert not revoked["trusted"] and revoked["identity_state"] == "revoked"
    with pytest.raises(RemoteError) as rejected:
        await mutate(admin, "hostkey.trust", probe_id=revoked["probe_id"], fingerprint=revoked["fingerprint"],
                     confirmed=True, replace=True)
    assert rejected.value.code == "host_key_revoked"
    assert not (admin.config.home / "known-hosts").exists()


@pytest.mark.parametrize("revoked_scope", ["bare", "port"])
async def test_revoked_entry_always_blocks_both_channels(administration, ssh_target, revoked_scope):
    from remote_mng.transports import list_remote_files, ssh_connection

    target, _ = ssh_target
    admin = administration
    admin.config.put("lab", target)
    known = Path(target["known_hosts"])
    exact = known.read_text(encoding="utf-8")
    bare = target["host"] + " " + exact.split(" ", 1)[1]
    trusted, revoked = (bare, exact) if revoked_scope == "port" else (exact, bare)
    known.write_text(trusted + "@revoked " + revoked, encoding="utf-8")
    probe = await admin.call("hostkey.probe", {"name": "lab"})
    assert probe["identity_state"] == "revoked" and not probe["trusted"]
    with pytest.raises(RemoteError) as blocked:
        async with ssh_connection(target):
            pytest.fail("Revocation must take precedence before authentication")
    assert blocked.value.code in {"host_key_untrusted", "host_key_revoked"}
    with pytest.raises(RemoteError) as files:
        await list_remote_files(target, "/")
    assert files.value.code == blocked.value.code


async def test_password_save_rechecks_generation_under_write_lock(administration, monkeypatch):
    admin = administration
    admin.config.put("lab", {"host": "board.invalid", "connect_timeout": 15.0, "transfer_timeout": 3600.0})
    config = admin.config.target("lab")
    before = admin.manager.target_check_binding("lab")
    save = admin.save_target

    async def replaced(params, **kwargs):
        admin.config.put("lab", {**config, "host": "new.invalid"})
        admin.config.put("lab", config)
        assert revision(admin) == params["expected_revision"]
        return await save(params, **kwargs)

    monkeypatch.setattr(admin, "save_target", replaced)
    with pytest.raises(RemoteError) as stale:
        await mutate(admin, "target.password.save", name="lab", password="fixture", remember_password=False,
                     expected_target_generation=before["target_generation"],
                     expected_target_config_fingerprint=before["target_config_fingerprint"])
    assert stale.value.code == "target_binding_changed"
    assert not admin.config.target("lab").get("password_ref")


async def test_hostkey_rotation_preserves_revocations_without_other_trust(administration, tmp_path):
    admin = administration
    revoked, first, second, unrelated = [asyncssh.generate_private_key("ssh-ed25519") for _ in range(4)]
    async with asyncssh.create_server(TestSSHServer, "127.0.0.1", 0, server_host_keys=[revoked]) as server:
        port = server.get_port()
        external = tmp_path / "known_hosts"
        denied = f"@revoked\t[127.0.0.1]:{port} ".encode() + revoked.export_public_key()
        original = b"unused.example " + unrelated.export_public_key() + b"  " + denied
        external.write_bytes(original)
        await mutate(admin, "target.create", name="lab", config={
            "host": "localhost", "port": port, "username": "tester", "known_hosts": str(external),
            "ssh_config": [], "client_keys": [], "connect_timeout": 3})
        assert (await admin.call("hostkey.probe", {"name": "lab"}))["identity_state"] == "revoked"
        for index, key in enumerate((first, second)):
            server.update(server_host_keys=[key])
            probe = await admin.call("hostkey.probe", {"name": "lab"})
            assert probe["identity_state"] == ("changed" if index else "unknown")
            result = await mutate(admin, "hostkey.trust", probe_id=probe["probe_id"],
                                  fingerprint=key.get_fingerprint("sha256"), confirmed=True, replace=bool(index))
            assert (await admin.manager.target_check("lab"))["fingerprint"] == probe["fingerprint"]
            assert b"unused.example" not in Path(result["known_hosts"]).read_bytes()
        assert external.read_bytes() == original
        server.update(server_host_keys=[revoked])
        rejected = await admin.call("hostkey.probe", {"name": "lab"})
        assert rejected["identity_state"] == "revoked" and not rejected["trusted"]
        with pytest.raises(RemoteError) as blocked:
            await mutate(admin, "hostkey.trust", probe_id=rejected["probe_id"],
                         fingerprint=rejected["fingerprint"], confirmed=True, replace=True)
        assert blocked.value.code == "host_key_revoked"


async def test_hostkey_changed_requires_explicit_replacement(administration, tmp_path):
    admin = administration
    old = asyncssh.generate_private_key("ssh-ed25519")
    replacement = asyncssh.generate_private_key("ssh-ed25519")
    old_fp = old.get_fingerprint("sha256")
    # The server fixture supplies the independent fingerprint used to confirm replacement.
    new_fp = replacement.get_fingerprint("sha256")
    async with asyncssh.create_server(TestSSHServer, "127.0.0.1", 0, server_host_keys=[old]) as server:
        port = server.get_port()
        external = tmp_path / "known_hosts"
        entry = f"[127.0.0.1]:{port} ".encode() + old.export_public_key()
        external.write_bytes(entry)
        await mutate(admin, "target.create", name="lab", config={
            "host": "127.0.0.1", "port": port, "username": "tester", "known_hosts": str(external),
            "ssh_config": [], "client_keys": [], "connect_timeout": 3})
        assert (await admin.manager.target_check("lab"))["fingerprint"] == old_fp

        server.update(server_host_keys=[replacement])
        with pytest.raises(RemoteError) as login:
            await admin.manager.target_check("lab")
        assert login.value.code == "host_key_untrusted"
        report = await admin.manager.target_inspect("lab")
        failed = next(item for item in report["checks"] if item["name"] == "connection")
        assert (failed["state"], failed["code"], failed["diagnostic"]["stage"]) == (
            "fail", "host_key_untrusted", "host_key")
        assert not report["connection"]["connected"]
        probe = await admin.call("hostkey.probe", {"name": "lab"})
        assert probe["previous_fingerprints"] == [old_fp] and probe["fingerprint"] == new_fp
        params = {"probe_id": probe["probe_id"], "fingerprint": new_fp, "expected_revision": probe["revision"],
                  "confirmed": True, "replace": True, "dry_run": False}
        for overrides, code in [({"confirmed": False}, "host_key_confirmation_required"),
                                ({"fingerprint": old_fp}, "host_key_fingerprint_mismatch"),
                                ({"replace": False}, "host_key_changed")]:
            with pytest.raises(RemoteError) as refused:
                await admin.call("hostkey.trust", {**params, **overrides})
            assert refused.value.code == code
        external.write_bytes(entry + b"# edited after the probe\n")
        with pytest.raises(RemoteError) as stale:
            await admin.call("hostkey.trust", params)
        assert stale.value.code == "host_key_conflict"
        assert revision(admin) == probe["revision"] and admin.config.target("lab")["known_hosts"] == str(external)
        assert not (admin.config.home / "known-hosts").exists()

        fresh = await admin.call("hostkey.probe", {"name": "lab"})
        params.update(probe_id=fresh["probe_id"], expected_revision=fresh["revision"])
        preview = await admin.call("hostkey.trust", {**params, "dry_run": True})
        assert preview["replaces_existing_key"] and not Path(preview["known_hosts"]).exists()
        accepted = await admin.call("hostkey.trust", params)
        managed = Path(admin.config.target("lab")["known_hosts"])
        assert accepted["trusted"] and managed.parent == admin.config.home / "known-hosts"
        assert managed.read_bytes() == f"[127.0.0.1]:{port} ".encode() + replacement.export_public_key()
        assert external.read_bytes() == entry + b"# edited after the probe\n"
        checked = await admin.manager.target_check("lab")
        assert checked["connected"] and checked["fingerprint"] == new_fp


async def test_hostkey_probe_rejects_reused_alias_before_connecting(administration, ssh_target, monkeypatch):
    admin = administration
    target, _ = ssh_target
    admin.config.put("lab", {**target, "connect_timeout": 3.0, "transfer_timeout": 3600.0})
    old = admin.manager.target_check_binding("lab")
    before = revision(admin)
    config = admin.config.target("lab")
    admin.config.remove("lab")
    admin.config.put("lab", config)
    assert revision(admin) == before
    network = AsyncMock()
    monkeypatch.setattr(asyncssh, "get_server_host_key", network)
    with pytest.raises(RemoteError) as stale:
        await admin.call("hostkey.probe", {"name": "lab", **{"expected_" + k: v for k, v in old.items()}})
    assert stale.value.code == "target_binding_changed"
    network.assert_not_awaited()
    assert not admin.probes


async def test_hostkey_probe_discards_reply_if_reviewed_revision_changed(administration, ssh_target, monkeypatch):
    admin = administration
    target, _ = ssh_target
    admin.config.put("lab", {**target, "connect_timeout": 3.0, "transfer_timeout": 3600.0})
    original = asyncssh.get_server_host_key

    async def changed_while_reading(*args, **kwargs):
        key = await original(*args, **kwargs)
        await mutate(admin, "profile.create", name="other", config={})
        return key

    monkeypatch.setattr(asyncssh, "get_server_host_key", changed_while_reading)
    with pytest.raises(RemoteError) as stale:
        await admin.call("hostkey.probe", {"name": "lab"})
    assert stale.value.code == "config_conflict"
    assert not admin.probes


@pytest.mark.parametrize("dry_run", [True, False])
async def test_hostkey_trust_rechecks_original_generation_even_at_identical_revision(administration, ssh_target, dry_run):
    admin = administration
    target, _ = ssh_target
    admin.config.put("lab", {**target, "connect_timeout": 3.0, "transfer_timeout": 3600.0})
    original = admin.config.target("lab")
    probe = await admin.call("hostkey.probe", {"name": "lab"})
    # Editing an endpoint twice can restore every configuration byte but still retire its original generation.
    admin.config.put("lab", {**original, "host": "replacement.invalid"})
    admin.config.put("lab", original)
    assert revision(admin) == probe["revision"]
    with pytest.raises(RemoteError) as stale:
        await admin.call("hostkey.trust", {"probe_id": probe["probe_id"], "fingerprint": probe["fingerprint"],
                         "expected_revision": probe["revision"], "confirmed": True, "dry_run": dry_run})
    assert stale.value.code == "target_binding_changed"
    assert not (admin.config.home / "known-hosts").exists()


async def test_same_verified_key_on_new_port_keeps_old_managed_trust_file(administration, tmp_path):
    admin = administration
    key = asyncssh.generate_private_key("ssh-ed25519")
    fingerprint = key.get_fingerprint("sha256")
    async with (asyncssh.create_server(TestSSHServer, "127.0.0.1", 0, server_host_keys=[key]) as first,
                asyncssh.create_server(TestSSHServer, "127.0.0.1", 0, server_host_keys=[key]) as second):
        await mutate(admin, "target.create", name="lab", config={"host": "127.0.0.1", "port": first.get_port(),
                     "known_hosts": str(tmp_path / "missing"), "client_keys": [], "ssh_config": [], "connect_timeout": 3})
        files = []
        for server in (first, second):
            if files:
                await mutate(admin, "target.patch", name="lab", patch={"port": server.get_port()})
            binding = admin.manager.target_check_binding("lab")
            probe = await admin.call("hostkey.probe", {"name": "lab", **{"expected_" + k: v for k, v in binding.items()}})
            assert probe["previous_fingerprints"] == [] and probe["fingerprint"] == fingerprint
            assert all(probe[k] == v for k, v in binding.items())
            params = {"probe_id": probe["probe_id"], "fingerprint": fingerprint, "expected_revision": probe["revision"],
                      "confirmed": True, "replace": False}
            preview = await admin.call("hostkey.trust", params)
            assert preview["replaces_existing_key"] is False
            saved = await admin.call("hostkey.trust", {**params, "dry_run": False})
            assert all(saved[k] == v for k, v in admin.manager.target_check_binding("lab").items())
            assert (await admin.manager.target_check("lab"))["fingerprint"] == fingerprint
            files.append(Path(saved["known_hosts"]))
        assert files[0] != files[1]
        for path, port in zip(files, [first.get_port(), second.get_port()]):
            assert path.read_bytes() == f"[127.0.0.1]:{port} ".encode() + key.export_public_key()


async def test_local_state_does_not_probe_targets(administration, monkeypatch):
    admin = administration
    await mutate(admin, "target.create", name="lab", config={"host": "never-contact.invalid"})
    async def forbidden(*args, **kwargs):
        raise AssertionError("overview must not connect to remote endpoints")
    monkeypatch.setattr(asyncssh, "get_server_host_key", forbidden)
    monkeypatch.setattr(asyncssh, "connect", forbidden)
    state = await admin.call("state")
    assert not state["remote_checked"]
    assert state["targets"][0]["config"]["host"] == "never-contact.invalid"


async def test_connection_passwords_are_atomic_memory_only_and_do_not_inherit_primary_env(administration):
    admin = administration
    secrets = {"jump": "PRIVATE_JUMP_PASSWORD", "transfer": "PRIVATE_TRANSFER_PASSWORD"}
    params = {"name": "device", "mode": "create", "config": {
        "host": "device.invalid", "password_env": "PRIMARY_PASSWORD",
        "jump": {"host": "jump.invalid", "username": "gateway"},
        "transfer": {"host": "files.invalid", "username": "files"}},
        "connection_passwords": secrets, "expected_revision": revision(admin)}
    preview = await admin.call("target.save", params)
    assert preview["password_updated"] is False
    assert admin.vault.list() == []
    for endpoint, secret in secrets.items():
        assert secret not in json.dumps(preview)
        with pytest.raises(RemoteError):
            resolve_reference(preview["config"][endpoint]["password_ref"])
    saved = await admin.call("target.save", {**params, "dry_run": False})
    assert saved["password_updated"] is True
    assert saved["config"]["transfer"]["password_env"] is None
    for endpoint, secret in secrets.items():
        assert resolve_reference(saved["config"][endpoint]["password_ref"]) == secret
        assert secret not in admin.config.path.read_text(encoding="utf-8")
        assert secret not in json.dumps(saved)
        assert secret not in json.dumps(await admin.call("config.export"))
        assert secret not in json.dumps(admin.manager.store.list())
        for backup in admin.backups():
            assert secret not in (admin.config.home / "config-backups" / backup["name"]).read_text(encoding="utf-8")
    # A later ordinary edit with blank password controls retains references.
    again = await mutate(admin, "target.save", name="device", mode="replace", config=saved["config"])
    assert again["password_updated"] is False
    assert again["config"]["transfer"]["password_ref"] == saved["config"]["transfer"]["password_ref"]


async def test_connection_password_rotation_conflict_and_failed_write_leave_all_credentials_unchanged(administration, monkeypatch):
    admin = administration
    cfg = {"host": "device.invalid", "jump": {"host": "jump.invalid"}, "transfer": {"host": "files.invalid"}}
    saved = await mutate(admin, "target.save", name="lab", mode="create", config=cfg,
                         password="original-primary", connection_passwords={"jump": "original-jump", "transfer": "original-transfer"})
    refs = [saved["config"]["password_ref"], saved["config"]["jump"]["password_ref"], saved["config"]["transfer"]["password_ref"]]
    expected = ["original-primary", "original-jump", "original-transfer"]
    params = {"name": "lab", "mode": "replace", "config": saved["config"], "password": "new-primary",
              "connection_passwords": {"jump": "new-jump", "transfer": "new-transfer"}, "expected_revision": revision(admin)}
    await admin.call("target.save", params)
    assert [resolve_reference(ref) for ref in refs] == expected
    with pytest.raises(RemoteError) as conflict:
        await admin.call("target.save", {**params, "expected_revision": "stale", "dry_run": False})
    assert conflict.value.code == "config_conflict"
    assert [resolve_reference(ref) for ref in refs] == expected
    params["config"]["encoding"] = "gbk"
    def failed_write(*args, **kwargs):
        raise OSError("fixture write refused")
    monkeypatch.setattr("remote_mng.administration.atomic_json", failed_write)
    with pytest.raises(OSError):
        await admin.call("target.save", {**params, "dry_run": False})
    assert [resolve_reference(ref) for ref in refs] == expected


@pytest.mark.parametrize("passwords", [None, [], {"unknown": "value"}, {"jump": ""}, {"jump": "valid", "transfer": None}])
async def test_invalid_connection_passwords_never_partially_commit(administration, passwords):
    admin = administration
    with pytest.raises(RemoteError):
        await admin.call("target.save", {"name": "lab", "mode": "create", "config": {
            "host": "device.invalid", "jump": {"host": "jump.invalid"}, "transfer": {"host": "files.invalid"}},
            "password": "primary-not-committed", "connection_passwords": passwords,
            "expected_revision": revision(admin), "dry_run": False})
    assert admin.vault.list() == []
    assert not admin.config.read()["targets"]


async def test_connection_password_without_endpoint_is_rejected_before_vault_commit(administration):
    admin = administration
    with pytest.raises(RemoteError) as error:
        await admin.call("target.save", {"name": "lab", "mode": "create", "config": {"host": "device.invalid"},
                                        "connection_passwords": {"jump": "secret"}, "expected_revision": revision(admin), "dry_run": False})
    assert error.value.code == "invalid_target"
    assert admin.vault.list() == []

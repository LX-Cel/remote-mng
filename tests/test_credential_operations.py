"""The password RPC shares the console's encrypted configuration transaction."""
import hashlib
import json

import pytest

from remote_mng import administration, credential_storage
from remote_mng.core import Manager
from remote_mng.credentials import resolve_reference
from remote_mng.errors import RemoteError


PASSPHRASE = "test-only passphrase for CLI operations"


@pytest.fixture
async def manager(tmp_path, monkeypatch):
    monkeypatch.setattr(credential_storage, "detect_backend", lambda: {"kind": "passphrase"})
    instance = Manager(tmp_path / "state")
    try:
        await instance.dispatch("vault.setup", {"passphrase": PASSPHRASE})
        instance.config.put("dev", {"host": "device.invalid", "password_env": "LOGIN_SECRET",
                                    "jump": {"host": "jump.invalid", "password_env": "JUMP_SECRET"},
                                    "transfer": {"host": "files.invalid", "password_env": "FILE_SECRET"}})
        yield instance
    finally:
        await instance.close()


async def reviewed_write(manager, endpoint="login", request_id="new-password", password="test-only device password"):
    result = await manager.dispatch("target.password.prepare", {"name": "dev", "endpoint": endpoint})
    return {"name": "dev", "endpoint": endpoint, "request_id": request_id, "password": password,
            "expected_revision": result["revision"], "expected_generation": result["target_generation"],
            "expected_fingerprint": result["target_config_fingerprint"]}


async def status(manager, request_id):
    return await manager.dispatch("target.password.status", {"name": "dev", "request_id": request_id})


async def test_password_shortcuts_only_match_the_configured_accounts(manager):
    targets = {
        "direct": {"protocol": "telnet", "host": "serial.invalid"},
        "board": {"protocol": "telnet", "host": "board.invalid", "transfer": {"host": "files.invalid",
                  "jump": {"host": "hop.invalid"}}},
        "shell": {"host": "shell.invalid", "jump": {"host": "hop.invalid"}},
        "adb": {"host": "adb.invalid", "client_keys": ["/path/to/key"],
                "transfer": {"host": "files.invalid", "client_keys": []}},
        "blocked": {"host": "blocked.invalid", "allowed_actions": ["session"],
                    "transfer": {"host": "files.invalid"}},
        "file": {"host": "file.invalid", "allowed_actions": ["transfer"]},
    }
    for name, config in targets.items():
        manager.config.put(name, config)
    expected = {"dev": [], "direct": [], "board": ["transfer", "transfer.jump"], "shell": ["login", "jump"],
                "adb": ["transfer"], "blocked": ["login"], "file": ["login"]}
    rows = (await manager.console.administration.state())["targets"]
    assert {r["name"]: r["password_endpoints"] for r in rows} == expected
    for name, endpoints in expected.items():
        result = await manager.dispatch("console.call", {"action": "target.get", "params": {"name": name}})
        assert result["password_endpoints"] == endpoints


@pytest.mark.parametrize(("transfer", "expected"), [
    ({}, {"target": "login", "jump": "jump"}),
    ({"client_keys": []}, {"jump": "jump"}),
    ({"client_keys": ["file-key"], "jump": None}, {"target": "transfer"}),
    ({"jump": {"host": "extra-hop", "client_keys": ["own-key"]}}, {"target": "login", "jump": "transfer.jump"}),
    ({"jump": {"host": "proxy-has-no-key"}}, {"target": "login"}),
])
async def test_file_key_sources_follow_actual_transfer_inheritance(manager, transfer, expected):
    manager.config.put("keys", {"host": "terminal.invalid", "client_keys": ["login-key"],
                                "jump": {"host": "hop", "client_keys": ["hop-key"]},
                                "transfer": {"host": "files.invalid", **transfer}})
    state = await manager.console.administration.state()
    on_page = next(t for t in state["targets"] if t["name"] == "keys")
    agent = await manager.dispatch("console.call", {"action": "target.get", "params": {"name": "keys"}})
    assert on_page["file_key_endpoints"] == agent["file_key_endpoints"] == expected


async def test_independent_file_key_can_be_repaired_without_touching_telnet(manager):
    config = {"protocol": "telnet", "host": "serial.invalid",
              "transfer": {"host": "files.invalid", "client_keys": ["key"],
                           "jump": {"host": "hop.invalid", "client_keys": ["working", "missing"]}}}
    manager.config.put("serial", config)
    admin = manager.console.administration
    t = admin.get_target("serial")
    config = t["config"]
    assert t["file_key_endpoints"] == {"target": "transfer", "jump": "transfer.jump"}
    patch = {"name": "serial", "expected_target_generation": t["target_generation"], "expected_revision": t["revision"],
             "patch": {"transfer": {"jump": {"client_keys": ["working", "repaired"]}}}}
    preview = await admin.call("target.patch", patch)
    assert preview["dry_run"] and admin.get_target("serial")["config"] == config
    result = await admin.call("target.patch", {**patch, "dry_run": False})
    config["transfer"]["jump"]["client_keys"][1] = "repaired"
    assert result["config"] == config
    assert t["target_generation"] == result["target_generation"]


@pytest.mark.parametrize(("extra", "transfer", "expected"), [
    ({}, {}, ["jump", "transfer"]),
    ({}, {"jump": None}, ["transfer"]),
    ({"login_steps": [{"expect": "Welcome"}]}, {}, ["transfer"]),
    ({}, {"jump": {"host": "relay.invalid"}}, ["transfer", "transfer.jump"]),
    ({"client_keys": ["missing-key"]}, {}, ["jump"]),
    ({"password_env": "LOGIN_SECRET"}, {}, ["jump"]),
])
async def test_file_only_accounts_follow_effective_inheritance(manager, extra, transfer, expected):
    manager.config.put("files", {"host": "terminal.invalid", "allowed_actions": ["transfer"],
                                 "jump": {"host": "terminal-hop.invalid"},
                                 "transfer": {"host": "files.invalid", **transfer}, **extra})
    item = await manager.dispatch("console.call", {"action": "target.get", "params": {"name": "files"}})
    assert item["password_endpoints"] == expected


async def test_deleting_account_does_not_advertise_password_updates(manager):
    manager.config.put("files", {"host": "files.invalid"})
    manager.lifecycle.deleting.add("files")
    try:
        rows = (await manager.console.administration.state())["targets"]
        item = next(r for r in rows if r["name"] == "files")
        assert "target_generation" not in item
        assert item["password_endpoints"] == []
    finally:
        manager.lifecycle.deleting.remove("files")


@pytest.mark.parametrize("via", ["receipted", "direct", "definition"])
async def test_remember_never_persists_a_different_temporary_password(manager, via):
    admin = manager.console.administration
    initial = manager.config.snapshot("dev")
    temporary = {"name": "dev", "password": "first synthetic", "dry_run": False, "remember_password": False,
                 "expected_revision": initial["revision"]}
    await admin.call("target.password.save", temporary)
    previous = admin.get_target("dev")
    action = "target.save" if via == "definition" else "target.password.save"
    preview = {"name": "dev", "remember_password": True, "expected_revision": previous["revision"]}
    if via == "definition":
        preview.update(mode="replace", config=previous["config"])
    checked = await admin.call(action, preview)
    assert checked["credential_revision"] == previous["credential_revision"]
    current = await admin.call("target.password.save", {**temporary, "expected_revision": checked["revision"],
                                                        "password": "second synthetic"})
    assert current["revision"] == previous["revision"]
    assert current["target_config_fingerprint"] == previous["target_config_fingerprint"]
    params = {**preview, "dry_run": False, "expected_target_generation": previous["target_generation"],
              "expected_target_config_fingerprint": previous["target_config_fingerprint"]}
    if via == "receipted":
        params.update(request_id="remember-bound")
    for extras in ({}, {"expected_credential_revision": checked["credential_revision"]}):
        with pytest.raises(RemoteError) as conflict:
            await manager.console.call(action, {**params, **extras})
        assert conflict.value.code in {"config_conflict", "invalid_argument", "invalid_params"}
        assert (await status(manager, "remember-bound"))["state"] == "not_found"
        assert admin.vault.status()["entry_count"] == 0
        assert resolve_reference(admin.get_target("dev")["config"]["password_ref"]) == "second synthetic"
    approved = (await admin.call(action, preview))["credential_revision"]
    assert approved != checked["credential_revision"]
    response = await manager.console.call(action, {**params, "expected_credential_revision": approved})
    assert response["password_updated"]
    assert "synthetic" not in json.dumps([response, checked, previous])
    assert admin.vault.status()["entry_count"] == 1


async def test_saving_new_password_does_not_promote_other_temporary_accounts(manager):
    admin = manager.console.administration
    initial = manager.config.snapshot("dev")
    params = {"mode": "replace", "name": "dev", "dry_run": False, "config": initial["config"],
              "expected_revision": initial["revision"]}
    first = await admin.call("target.save", {**params, "connection_passwords": {"jump": "synthetic temporary"}})
    updated = await admin.call("target.save", {**params, "config": first["config"], "expected_revision": first["revision"],
                                              "password": "new login", "remember_password": True})
    assert updated["config"]["jump"] == first["config"]["jump"]
    assert updated["config"]["jump"]["password_ref"].startswith("memory:")
    assert admin.vault.status()["entry_count"] == 1


async def test_receipted_remember_rejects_missing_or_unreviewed_credentials(manager):
    request = await reviewed_write(manager)
    params = {"name": "dev", "remember_password": True, "dry_run": False, "request_id": "remember-bound",
              "expected_revision": request["expected_revision"], "expected_target_generation": request["expected_generation"],
              "expected_target_config_fingerprint": request["expected_fingerprint"]}
    for changes in ({}, {"dry_run": True}, {"remember_password": False}, {"password": "do-not-overwrite"}):
        with pytest.raises(RemoteError) as denied:
            await manager.console.call("target.password.save", {**params, **changes})
        assert denied.value.code in {"invalid_params", "invalid_argument", "invalid_credential"}
    assert (await status(manager, "remember-bound"))["state"] == "not_found"
    assert manager.config.snapshot("dev")["revision"] == request["expected_revision"]


async def test_transfer_jump_password_is_scoped_to_explicit_hop_and_recoverable(manager):
    select = {"name": "dev", "endpoint": "transfer.jump"}
    with pytest.raises(RemoteError) as inherited:
        await manager.dispatch("target.password.prepare", select)
    assert inherited.value.code == "endpoint_not_configured"
    cfg = manager.config.snapshot("dev")["config"]
    cfg["transfer"]["jump"] = {"host": "gateway.invalid", "username": "relay", "password_env": "HOP_SECRET"}
    manager.config.put("dev", cfg)
    prepared = await manager.dispatch("target.password.prepare", select)
    assert prepared["host"] == "gateway.invalid"
    request = await reviewed_write(manager, "transfer.jump", "file-gateway")
    receipt = await manager.console.call("target.password.set", request)
    assert receipt == await status(manager, "file-gateway")
    assert receipt["state"] == "succeeded" and receipt["endpoint"] == "transfer.jump"
    assert receipt == await manager.dispatch("target.password.set", request)
    with pytest.raises(RemoteError) as conflict:
        await manager.dispatch("target.password.set", {**request, "endpoint": "jump"})
    assert conflict.value.code == "request_conflict"
    saved = manager.config.snapshot("dev")["config"]
    assert resolve_reference(saved["transfer"]["jump"]["password_ref"]) == request["password"]
    current = await reviewed_write(manager, "transfer.jump")
    await manager.console.call("target.password.save", {
        **select, "expected_revision": current["expected_revision"], "dry_run": False,
        "expected_target_generation": current["expected_generation"],
        "expected_target_config_fingerprint": current["expected_fingerprint"], "password": "temporary file hop"})
    latest = manager.config.snapshot("dev")["config"]
    assert resolve_reference(latest["transfer"]["jump"]["password_ref"]) == "temporary file hop"
    for snapshot in (saved, latest):
        assert snapshot["jump"] == cfg["jump"]
        assert snapshot["transfer"]["password_env"] == "FILE_SECRET"
        assert snapshot["password_env"] == "LOGIN_SECRET"
        assert "password_env" not in snapshot["transfer"]["jump"]
        assert request["password"] not in json.dumps(snapshot)


async def test_console_login_recovery_only_updates_reviewed_endpoint_and_shares_receipt(manager):
    request = await reviewed_write(manager, "jump", "ui-repair")
    saved = await manager.console.call("target.password.set", request)
    assert saved == await status(manager, "ui-repair")
    assert saved == await manager.console.call("target.password.status", {"name":"dev", "request_id":"ui-repair"})
    assert saved["state"] == "succeeded"
    current = await reviewed_write(manager, "transfer")
    transient = {"name":"dev", "expected_revision":current["expected_revision"], "endpoint":"transfer",
                 "expected_target_generation":current["expected_generation"],
                 "expected_target_config_fingerprint":current["expected_fingerprint"], "dry_run":False,
                 "password":"temporary for transfer"}
    with pytest.raises(RemoteError) as replaced:
        await manager.console.call("target.password.save", {**transient, "expected_target_generation":"stale"})
    assert replaced.value.code == "target_binding_changed"
    await manager.console.call("target.password.save", transient)
    latest = manager.config.snapshot("dev")["config"]
    assert latest["password_env"] == "LOGIN_SECRET" and "password_ref" not in latest
    assert resolve_reference(latest["jump"]["password_ref"]) == request["password"]
    assert resolve_reference(latest["transfer"]["password_ref"]) == transient["password"]
    assert transient["password"] not in json.dumps(latest)


async def test_each_endpoint_publishes_only_its_password_and_preserves_original_receipt(manager):
    requests = []
    for endpoint in ("login", "jump", "transfer"):
        password = f"synthetic password only for {endpoint}"
        request = await reviewed_write(manager, endpoint, f"password-{endpoint}", password)
        requests.append(request)
        result = await manager.dispatch("target.password.set", request)
        assert result["state"] == "succeeded" and result["endpoint"] == endpoint
        assert result["password_updated"] and not result["remote_checked"]
        assert await status(manager, request["request_id"]) == result
        config = manager.config.snapshot("dev")["config"]
        selected = config if endpoint == "login" else config[endpoint]
        assert resolve_reference(selected["password_ref"]) == password
        assert not selected.get("password_env")
        assert all((config if previous["endpoint"] == "login" else config[previous["endpoint"]])["password_ref"]
                   for previous in requests)
    original = await status(manager, requests[0]["request_id"])
    assert await manager.dispatch("target.password.set", {**requests[0], "password": "different"}) == original
    with pytest.raises(RemoteError) as conflict:
        await manager.dispatch("target.password.set", {**requests[0], "endpoint": "transfer"})
    assert conflict.value.code == "request_conflict"
    for request in requests:
        raw = request["password"].encode()
        for location in manager.config.home.rglob("*"):
            if location.is_file():
                saved = location.read_bytes()
                assert raw not in saved, location.name
                assert hashlib.sha256(raw).hexdigest().encode() not in saved, location.name
        assert request["password"] not in json.dumps(await status(manager, request["request_id"]))


async def test_changed_device_and_missing_endpoint_reject_before_saving(manager):
    request = await reviewed_write(manager)
    before = manager.console.administration.vault.path.read_bytes()
    manager.config.put("dev", {"host": "another.invalid"})
    with pytest.raises(RemoteError) as conflict:
        await manager.dispatch("target.password.set", request)
    assert conflict.value.code == "config_conflict"
    replacement = await reviewed_write(manager)
    replacement["expected_generation"] = request["expected_generation"]
    with pytest.raises(RemoteError) as changed:
        await manager.dispatch("target.password.set", replacement)
    assert changed.value.code == "target_binding_changed"
    with pytest.raises(RemoteError) as endpoint:
        await manager.dispatch("target.password.prepare", {"name": "dev", "endpoint": "transfer"})
    assert endpoint.value.code == "endpoint_not_configured"
    assert (await status(manager, request["request_id"]))["state"] == "not_found"
    assert manager.console.administration.vault.path.read_bytes() == before


async def test_failed_config_write_rolls_back_and_settles_the_receipt(manager, monkeypatch):
    await manager.dispatch("target.password.set", await reviewed_write(manager))
    retry = await reviewed_write(manager, request_id="attempt-that-fails", password="replacement test-only value")
    before_vault = manager.console.administration.vault.path.read_bytes()
    before_config = manager.config.path.read_bytes()
    write = administration.atomic_json

    def broken(path, document):
        if path == manager.config.path:
            raise OSError("simulated config failure")
        write(path, document)

    with monkeypatch.context() as patched:
        patched.setattr(administration, "atomic_json", broken)
        with pytest.raises(RemoteError) as failure:
            await manager.dispatch("target.password.set", retry)
    receipt = await status(manager, retry["request_id"])
    assert receipt["state"] == "not_applied"
    assert failure.value.details["receipt"] == receipt
    assert await manager.dispatch("target.password.set", retry) == receipt
    assert manager.console.administration.vault.path.read_bytes() == before_vault
    assert manager.config.path.read_bytes() == before_config


async def test_published_configuration_recovers_even_if_post_commit_work_fails(manager, monkeypatch):
    request = await reviewed_write(manager)

    def failed_post_commit(*args):
        raise OSError("simulated failure after config publication")

    monkeypatch.setattr(manager.monitoring, "repair_target", failed_post_commit)
    result = await manager.dispatch("target.password.set", request)
    assert result["state"] == "succeeded"
    assert await status(manager, request["request_id"]) == result
    assert resolve_reference(manager.config.snapshot("dev")["config"]["password_ref"]) == request["password"]

"""CLI and full MCP exercise the same administration transactions without a browser."""
# ruff: noqa: F811 -- imported loopback fixtures are requested by name
import io
import json
from pathlib import Path

import asyncssh
import pytest

from remote_mng import cli, mcp_server
from remote_mng.client import Client
from remote_mng.core import Manager
from remote_mng.errors import RemoteError
from test_cli_mcp import _run_cli, _wait_stopped
from test_transports import ssh_target, telnet_target  # noqa: F401


@pytest.fixture
async def admin(tmp_path, monkeypatch):
    manager = Manager(tmp_path / "state")

    class LocalClient:
        def __init__(self, **kwargs):
            self.call = manager.dispatch

    monkeypatch.setattr(cli, "Client", LocalClient)
    monkeypatch.setattr(mcp_server, "Client", LocalClient)
    try:
        yield manager
    finally:
        await manager.close()


@pytest.fixture
def run(tmp_path):
    parser = cli.build_parser()

    async def invoke(*args, data=None):
        if data is not None:
            path = tmp_path / "input.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            args = (*args, "--file", str(path))
        return await cli.dispatch(parser.parse_args(["--json", *args]))
    return invoke


async def test_cli_ssh_enrollment_and_real_mcp_readback_without_console(tmp_path, ssh_target):
    config, _ = ssh_target
    # Verify against the server fixture's separate reference, never trust the probe itself.
    reference = Path(config["known_hosts"]).read_text(encoding="utf-8").split(" ", 1)[1]
    fingerprint = asyncssh.import_public_key(reference).get_fingerprint("sha256")
    home = tmp_path / "isolated"
    client = Client(home=home, autostart=False)
    device = tmp_path / "board.json"
    device.write_text(json.dumps({**config, "known_hosts": str(tmp_path / "missing")}), encoding="utf-8")

    async def invoke(*args):
        code, value = await _run_cli(home, *args)
        assert code == 0, value
        return value

    try:
        await invoke("server", "start")
        save = ("target", "save", "lab", "--file", str(device))
        preview = await invoke(*save)
        assert preview["dry_run"] and not await invoke("target", "list")
        saved = await invoke(*save, "--revision", preview["revision"], "--apply")
        binding = ("--expected-generation", saved["target_generation"],
                   "--expected-fingerprint", saved["target_config_fingerprint"])
        key = await invoke("target", "hostkey", "probe", "lab", *binding)
        assert not key["trusted"] and key["fingerprint"] == fingerprint
        trust = ("target", "hostkey", "trust", key["probe_id"], "--fingerprint", fingerprint,
                 "--revision", key["revision"], "--confirm")
        assert (await invoke(*trust))["dry_run"]
        assert not (home / "known-hosts").exists()
        applied = await invoke(*trust, "--apply")
        assert applied["trusted"]
        mcp = mcp_server.create_server(home=home)
        checked = (await mcp.call_tool("target_get", {"name": "lab"})).structured_content
        assert checked["revision"] == applied["revision"]
        assert checked["config"]["known_hosts"] == applied["known_hosts"]
        check = await mcp.call_tool("target_check", {"target": "lab",
            "expected_target_generation": checked["target_generation"],
            "expected_target_config_fingerprint": checked["target_config_fingerprint"]})
        assert check.structured_content["connected"]
    finally:
        if await client.healthy(client.info()):
            await client.call("server.stop", {})
            await _wait_stopped(client)


async def test_profile_rejects_stale_revision_and_never_reopens_on_duplicate(admin, run, telnet_target):
    admin.config.put("lab", telnet_target)
    spec = {"enter": "frontend", "prompt": "tester: frontend", "timeout": 3}
    preview = await run("profile", "create", "ti", data=spec)
    assert preview["dry_run"] and not await run("profile", "list")
    with pytest.raises(RemoteError, match="revision"):
        await run("profile", "create", "ti", "--apply", data=spec)
    made = await run("profile", "create", "ti", "--revision", preview["revision"], "--apply", data=spec)
    assert (await run("profile", "get", "ti"))["config"] == spec
    command = ("profile", "test", "ti", "--target", "lab", "--request-id", "front-end", "--revision")
    with pytest.raises(RemoteError) as conflict:
        await run(*command, preview["revision"])
    assert conflict.value.code == "config_conflict" and not admin.sessions
    opened = await run(*command, made["revision"])
    assert opened["profile_observation"]["matched"]
    patched = await run("profile", "patch", "ti", "--revision", made["revision"], "--apply", data={"timeout": 5})
    assert patched["config"]["timeout"] == 5
    duplicate = await run(*command, made["revision"])
    assert duplicate["duplicate"] and duplicate["id"] == opened["id"] and len(admin.sessions) == 1
    await admin.session_close(opened["id"], opened["control_token"])
    await run("profile", "delete", "ti", "--apply", "--revision", patched["revision"])
    assert not await run("profile", "list")


async def test_template_and_config_transactions_round_trip_and_preserve_backups(admin, run, tmp_path):
    spec = {"kind": "exec", "command": "echo board"}
    preview = await run("template", "create", "smoke", data=spec)
    made = await run("template", "create", "smoke", "--apply", "--revision", preview["revision"], data=spec)
    assert (await run("template", "list"))["templates"] == [{"name": "smoke", "config": spec}]
    with pytest.raises(RemoteError) as conflict:
        await run("template", "patch", "smoke", "--revision", preview["revision"], data={"timeout": 42})
    assert conflict.value.code == "config_conflict"
    patched = await run("template", "patch", "smoke", "--apply", "--revision", made["revision"], data={"timeout": 42})
    assert patched["config"]["timeout"] == 42
    path = tmp_path / "config-copy.json"
    assert not (await run("config", "export", "--output", str(path)))["includes_credentials"]
    with pytest.raises(RemoteError) as exists:
        await run("config", "export", "--output", str(path))
    assert exists.value.code == "output_exists"
    removed = await run("template", "delete", "smoke", "--revision", patched["revision"], "--apply")
    filename = Path(removed["backup_path"]).name
    assert filename in {row["name"] for row in (await run("config", "backups"))["backups"]}
    assert (await run("config", "restore", filename))["dry_run"]
    assert (await run("config", "import", "--file", str(path)))["dry_run"]
    await run("config", "restore", filename, "--apply", "--revision", removed["revision"])
    assert (await run("template", "get", "smoke"))["config"] == patched["config"]
    changed = await run("settings", "patch", "--apply", "--revision", patched["revision"], data={"default_timeout": 11})
    assert set(changed["config"]) == {"settings"}
    assert (await run("settings", "get"))["settings"]["default_timeout"] == 11


async def test_credential_input_never_returned_and_deletion_requires_review(admin, run, monkeypatch):
    marker = "private-test-credential"
    monkeypatch.setattr(cli.sys, "stdin", io.TextIOWrapper(io.BytesIO((marker + "\n").encode())))
    receipt = await run("credential", "set", "lab-login", "--stdin")
    before = await run("credential", "list")
    admin.config.put("lab", {"host": "lab.invalid", "password_ref": receipt["reference"]})
    after = await run("credential", "list")
    assert after["credentials"][0]["used_by"] == [{"target": "lab", "field": "password_ref"}]
    assert marker not in json.dumps([receipt, before, after, await run("config", "export")])
    command = ("credential", "delete", receipt["reference"], "--revision")
    with pytest.raises(RemoteError):
        await run(*command, after["revision"])
    with pytest.raises(RemoteError) as conflict:
        await run(*command, before["revision"], "--confirm")
    assert conflict.value.code == "config_conflict"
    assert (await run(*command, after["revision"], "--confirm"))["removed"]
    assert not (await run("credential", "list"))["credentials"][0]["available"]


async def test_credential_delete_cannot_skip_review_or_reuse_it_after_rotation(admin):
    async def call(action, **params):
        return await admin.dispatch("console.call", {"action": "credential." + action, "params": params})

    first = await call("set", name="lab", value="synthetic-initial")
    ref = first["reference"]
    revision = (await call("list"))["revision"]
    reviewed = {"name": ref, "expected_revision": revision, "confirmed": True}
    for invalid in ({"name": "lab"}, {"name": ref, "confirmed": True},
                    {**reviewed, "name": "lab"}, {**reviewed, "confirmed": 1},
                    {**reviewed, "confirmed": False}):
        with pytest.raises(RemoteError) as rejected:
            await call("delete", **invalid)
        assert rejected.value.code in {"confirmation_required", "config_conflict"}
        assert (await call("list"))["credentials"][0]["available"]
    replacement = await call("set", name="lab", value="synthetic-replacement")
    assert replacement["reference"] == ref
    with pytest.raises(RemoteError) as conflict:
        await call("delete", **reviewed)
    assert conflict.value.code == "config_conflict"
    current = await call("list")
    assert current["credentials"][0]["available"]
    assert (await call("delete", **{**reviewed, "expected_revision": current["revision"]}))["removed"]


async def test_replacement_requires_the_identity_returned_by_the_original_preview(admin, run):
    from mcp.server.mcpserver.exceptions import ToolError

    admin.config.put("lab", {"host": "same.invalid"})
    initial = await run("target", "get", "lab")
    edit = ("target", "save", "lab", "--replace", "--revision", initial["revision"])
    config = {"host": "new.invalid"}
    plan = await run(*edit, data=config)
    for key in ("target_generation", "target_config_fingerprint"):
        assert plan[key] == initial[key]
    server = mcp_server.create_server()
    apply = {"name": "lab", "config": config, "mode": "replace", "dry_run": False,
             "expected_revision": plan["revision"]}
    with pytest.raises(ToolError, match="invalid_params"):
        await server.call_tool("target_save", apply)
    with pytest.raises(RemoteError) as missing:
        await run(*edit, "--apply", data=config)
    assert missing.value.code == "invalid_params"
    assert (await run("target", "get", "lab"))["config"] == initial["config"]
    saved = await run(*edit, "--expected-generation", plan["target_generation"], "--expected-fingerprint",
                      plan["target_config_fingerprint"], "--apply", data=config)
    assert saved["config"]["host"] == config["host"]


@pytest.mark.parametrize("apply_via", ["cli", "mcp"])
async def test_remember_login_only_keeps_temporary_jump_and_transfer(admin, run, apply_via):
    await admin.console.call("vault.setup", {"passphrase": "fixture-only-passphrase"})
    revision = (await run("settings", "get"))["revision"]
    device = {"host": "lab.invalid", "jump": {"host": "jump.invalid"}, "transfer": {"host": "files.invalid"}}
    original = await admin.console.call("target.save", {
        "name": "lab", "config": device, "mode": "create", "expected_revision": revision, "dry_run": False,
        "password": "fixture-login-secret", "connection_passwords": {"jump": "fixture-hop", "transfer": "fixture-file"},
    })
    cmd = ("target", "password", "remember", "lab")
    preview = await run(*cmd)
    assert preview["dry_run"] and preview["revision"] == original["revision"]
    assert (await run("target", "get", "lab"))["config"] == original["config"]
    assert (await run("vault", "status"))["entry_count"] == 0
    with pytest.raises(RemoteError) as stale:
        await run(*cmd, "--revision", revision, "--apply")
    assert stale.value.code == "config_conflict"
    if apply_via == "cli":
        saved = await run(*cmd, "--revision", preview["revision"], "--credential-revision",
                          preview["credential_revision"], "--apply")
    else:
        server = mcp_server.create_server()
        params = {"name": "lab", "expected_revision": preview["revision"], "dry_run": False,
                  "expected_credential_revision": preview["credential_revision"]}
        saved = (await server.call_tool("target_password_remember", params)).structured_content
    assert saved["password_updated"] and saved["config"]["password_ref"].startswith("vault:")
    assert (await run("vault", "status"))["entry_count"] == 1
    for endpoint in ("jump", "transfer"):
        assert saved["config"][endpoint] == original["config"][endpoint]
        assert saved["config"][endpoint]["password_ref"].startswith("memory:")
    assert "fixture-login-secret" not in json.dumps([preview, saved])
    with pytest.raises(RemoteError) as already_saved:
        await run(*cmd)
    assert already_saved.value.code == "invalid_credential"


@pytest.mark.parametrize("first", ["cli", "mcp"])
async def test_remember_existing_password_is_bound_and_recovered_across_clients(admin, run, first):
    await admin.console.call("vault.setup", {"passphrase": "fixture-only-passphrase"})
    revision = (await run("settings", "get"))["revision"]
    original = await admin.console.call("target.save", {
        "name": "lab", "mode": "create", "expected_revision": revision, "dry_run": False,
        "config": {"host": "lab.invalid", "transfer": {"host": "transfer.invalid"}},
        "password": "fixture-temporary-main", "connection_passwords": {"transfer": "fixture-temporary-file"}})
    cmd = ("target", "password", "remember", "lab")
    preview = await run(*cmd)
    assert preview["target_generation"] == original["target_generation"]
    assert preview["target_config_fingerprint"] == original["target_config_fingerprint"]
    checked = {"name": "lab", "expected_revision": preview["revision"], "dry_run": False,
               "expected_credential_revision": preview["credential_revision"],
               "expected_target_generation": preview["target_generation"],
               "expected_target_config_fingerprint": preview["target_config_fingerprint"], "request_id": "keep-one"}
    with pytest.raises(RemoteError) as changed:
        await admin.console.call("target.password.save", {**checked, "remember_password": True,
                                                         "expected_target_generation": "old"})
    assert changed.value.code == "target_binding_changed"
    assert (await run("vault", "status"))["entry_count"] == 0
    server = mcp_server.create_server()

    async def submit(mode):
        if mode == "mcp":
            response = await server.call_tool("target_password_remember", checked)
            assert not response.is_error
            return response.structured_content
        return await run(*cmd, "--revision", preview["revision"], "--apply", "--request-id", "keep-one",
                         "--credential-revision", preview["credential_revision"],
                         "--expected-generation", preview["target_generation"],
                         "--expected-fingerprint", preview["target_config_fingerprint"])

    saved = await submit(first)
    assert saved["state"] == "succeeded" and saved["request_id"] == "keep-one"
    assert saved["endpoint"] == "login" and saved["reviewed_revision"] == preview["revision"]
    assert saved == await submit("mcp" if first == "cli" else "cli")
    assert saved == await run("target", "password", "status", "lab", "--request-id", "keep-one")
    assert saved == await admin.console.call("target.password.status", {"name": "lab", "request_id": "keep-one"})
    assert "fixture-temporary-" not in json.dumps(saved)
    assert (await run("vault", "status"))["entry_count"] == 1
    updated = (await run("target", "get", "lab"))["config"]
    assert updated["password_ref"].startswith("vault:")
    assert updated["transfer"] == original["config"]["transfer"]


async def test_local_guard_failures_never_connect_to_replaced_device(admin, run):
    admin.config.put("lab", {"host": "lab.invalid"})
    for action in ("install", "health", "storage"):
        with pytest.raises(RemoteError) as conflict:
            await run("helper", action, "lab", "--revision", "stale")
        assert conflict.value.code == "config_conflict"
    for action in ("check", "inspect", "inspect-start"):
        extra = ["--request-id", "inspect-1"] if action == "inspect-start" else []
        with pytest.raises(RemoteError) as conflict:
            await run("target", action, "lab", "--expected-generation", "old", "--expected-fingerprint", "old", *extra)
        assert conflict.value.code == "target_binding_changed"
    with pytest.raises(RemoteError) as missing:
        await run("target", "inspect-request", "lab", "inspect-1")
    assert missing.value.code == "not_found"
    old = await run("monitor", "status", "lab")
    saved = await run("monitor", "configure", "lab", "--interval", "47")
    assert saved["settings"]["interval"] == 47
    with pytest.raises(RemoteError) as stale:
        await run("monitor", "configure", "lab", "--interval", "49", "--revision", str(old["revision"]))
    assert stale.value.code == "monitor_conflict"


async def test_mcp_administration_has_bounded_tools_and_shared_revisions(admin, run):
    server = mcp_server.create_server()
    tools = {tool.name: tool for tool in await server.list_tools()}
    assert not {"console_call", "admin_call", "credential_set"} & tools.keys()
    for name in ("settings_get", "config_backups", "credential_list", "device_group_list", "profile_get",
                 "template_get", "target_inspect_request", "target_ssh_preview"):
        assert tools[name].annotations.read_only_hint
    for name in ("config_import", "config_restore", "settings_patch", "credential_delete", "vault_lock",
                 "target_save", "profile_create", "profile_test", "template_patch", "template_run", "hostkey_trust"):
        assert not tools[name].annotations.read_only_hint
    revision = (await run("settings", "get"))["revision"]
    create = {"name": "frontend", "config": {"enter": "ti"}, "expected_revision": revision}
    assert (await server.call_tool("profile_create", create)).structured_content["dry_run"]
    changed = (await server.call_tool("profile_create", {**create, "dry_run": False})).structured_content
    assert (await run("profile", "get", "frontend"))["revision"] == changed["revision"]
    group = (await server.call_tool("device_group_create", {"name": "lab", "expected_revision": 0})).structured_content
    assert (await run("target", "group", "list"))["members"] == group["members"]

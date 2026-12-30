"""Use the published UI → Agent table as an executable inventory, without opening a browser."""
import asyncio
import json
from pathlib import Path
import re
from unittest.mock import AsyncMock

from aiohttp import web
import pytest

from remote_mng import agent_runtime, cli, console_api, device_packages, mcp_server, testing_console, updates
from remote_mng.core import Manager
from remote_mng.dashboard import install_dashboard
from remote_mng.workflows import WORKFLOW_ACTIONS


ROOT = Path(__file__).resolve().parents[1]
INVENTORY = ROOT / "docs/ui-agent-parity.md"
STATIC = {"GET /ui/", "GET /ui/{asset}", "GET /update/", "GET /update/{asset}"}
# Browser-only grants are separate from the observable business actions on GET /live.
BROWSER = {"POST launch", "POST device-groups/view", "POST sessions/view", "POST sessions/{id}/heartbeat",
           "POST sessions/{id}/live", "GET workflows/authoring", "GET editor-channels", "POST editor-channels"}
# Plaintext never traverses MCP. Check the original request through target_password_status.
HIDDEN_INPUT = {"POST admin/credential.set", "POST admin/target.password.set"}
REGISTRIES = {
    "POST admin/{action}": console_api._ADMIN_FIELDS,
    "POST workflows/{action}": WORKFLOW_ACTIONS,
    "POST testing/{action}": testing_console._ACTIONS,
    "POST testing/runs/{id}/{action}": testing_console._RUN_ACTIONS,
    "POST agent-cli/{action}": agent_runtime.PROFILE_PARAMS,
    "POST agent-runs/{id}/{action}": agent_runtime.RUN_PARAMS,
    "POST device-packages/{action}": device_packages._FIELDS,
}


def inventory():
    rows = {}
    for line in INVENTORY.read_text(encoding="utf-8").splitlines():
        if not line.startswith("| `"):
            continue
        endpoint, commands, tools = (column.strip() for column in line.strip("|").split("|"))
        key = endpoint.strip("`")
        assert key not in rows, f"Duplicate route {key}"
        rows[key] = (re.findall(r"`([^`]+)`", commands), re.findall(r"`([^`]+)`", tools))
    return rows


def registered(app):
    """Read the actual aiohttp router, including each alternative in bounded action routes."""
    for route in app.router.routes():
        if route.method == "HEAD":  # aiohttp automatically adds HEAD to every GET route
            continue
        path = route.resource.canonical.removeprefix("/ui/api/")
        key = f"{route.method} {path}"
        if key in STATIC:
            continue
        slot = re.search(r"\{(action|group)\}", path)
        if slot is None:
            yield key
            continue
        pattern = route.get_info()["pattern"].pattern
        select = re.search(r"\(\?P<" + slot[1] + r">([^)]+)\)", pattern)
        assert select, key
        if select[1] == "[^{}/]+":
            assert key in REGISTRIES, f"Unreviewed dynamic route {key}"
            actions = set(REGISTRIES[key])
        else:
            assert re.fullmatch(r"[a-z0-9._-]+(?:\|[a-z0-9._-]+)*", select[1]), pattern
            actions = set(select[1].split("|"))
            if key in REGISTRIES:
                assert actions == set(REGISTRIES[key]), key
        for action in actions:
            yield key.replace(slot[0], action)


@pytest.fixture
async def routes(tmp_path):
    paths = set()
    manager = Manager(tmp_path / "local")
    try:
        # The Web IDE has an additional launch exchange. Agent runtime routes are local only.
        for console in (None, object()):
            app = web.Application()
            install_dashboard(app, manager, "t" * 40, lambda: {}, web_console=console)
            paths.update(registered(app))
    finally:
        await manager.close()
    home = tmp_path / "updater"
    updates._directory(home, create=True)
    monitor = await updates._monitor(home, {"id": "a" * 32})
    try:
        paths.update(registered(monitor.app))
    finally:
        await monitor.cleanup()
    return paths


async def test_all_console_routes_have_reviewed_agent_equivalents(routes):
    rows = inventory()
    assert routes == set(rows), "Update docs/ui-agent-parity.md and implement any missing native operations"
    assert {route for route, (commands, _) in rows.items() if not commands} == BROWSER
    assert {route for route, (_, tools) in rows.items() if not tools} == BROWSER | HIDDEN_INPUT


def test_each_business_action_is_a_public_cli_command_with_review_options():
    schema = cli.command_schema()["cli"]
    missing = []
    for route, (commands, _) in inventory().items():
        for command in commands:
            item = schema
            for token in command.split():
                if token.startswith("--"):
                    if not any(token in option["flags"] for option in item["arguments"]):
                        missing.append((route, command, token))
                elif token in item["commands"]:
                    item = item["commands"][token]
                else:
                    missing.append((route, command, token))
                    break
    assert not missing, missing


async def test_full_mcp_has_typed_tools_and_identity_guards(tmp_path):
    server = mcp_server.create_server(home=tmp_path)
    tools = {t.name: set(t.input_schema["properties"]) for t in await server.list_tools()}
    rows = inventory()
    missing = {(route, tool) for route, (_, names) in rows.items() for tool in names if tool not in tools}
    assert not missing, missing
    assert not {"admin_call", "console_call", "credential_set", "target_password_set"} & tools.keys()
    assert {"name", "request_id"} <= tools["target_password_status"]
    assert {"expected_target_generation", "expected_target_config_fingerprint", "expected_credential_revision",
            "request_id"} <= tools["target_password_remember"]
    assert {"new", "session_id", "request_id"} <= tools["session_shared"]
    for name in ("credential_list", "credential_delete", "target_save", "target_password_remember", "vault_setup", "vault_unlock"):
        assert not {"value", "password", "connection_passwords", "passphrase"} & tools[name]
    for name in ("target_check", "target_inspect", "target_inspect_start", "hostkey_probe", "profile_test", "target_save"):
        assert {"expected_target_generation", "expected_target_config_fingerprint"} <= tools[name], name
    for name in ("helper_install", "helper_health", "helper_storage", "helper_install_at"):
        assert {"expected_revision", "expected_target_generation"} <= tools[name], name
    for stem in ("profile", "template"):
        for verb in ("create", "patch", "delete"):
            assert {"expected_revision", "dry_run"} <= tools[f"{stem}_{verb}"]
    assert {"probe_id", "fingerprint", "expected_revision", "confirmed", "replace", "dry_run"} <= tools["hostkey_trust"]
    assert {"expected_generation", "expected_config_fingerprint", "expected_revision"} <= tools["monitor_configure"]
    assert {"repository", "tag"} <= tools["update_check"]
    assert {"plan_id", "confirm_end_sessions"} <= tools["update_start"]
    assert {"version", "confirm_end_sessions"} <= tools["update_rollback"]
    assert {"update_id", "confirm_end_sessions"} <= tools["update_recover"]


# Static routes and the literal prefixes of composed URLs are checked at their call sites.
# Dynamic suffixes are covered by the complete route and action registries above.
CALL = re.compile(
    r"""(?:(\w+)\.)?\b(api|adminCall|previewChange|fetch|post|upload|download|mutate|read|sessionApi|"""
    r"""act|mutateGroup|runUpdateAction|readState)\(\s*"""
    r"""(['"`])([^'"`\n]+)\3(\s*\+)?"""
)
LOCAL_API = {"testing.js": "testing/", "files.js": "files/", "workflows.js": "workflows/",
             "workflow-environments.js": "workflows/", "task-locations.js": "workflows/"}
FRONTEND_ACTIONS = {"act": "agent-runs/{id}/", "runUpdateAction": "update/", "mutateGroup": "admin/device_group."}
ENCODED_SUFFIX = re.compile(r"""\s*encodeURIComponent\([^)]+\)\s*\+\s*['"](/[^'"]+)['"]""")
ENCODED_REQUEST = re.compile(r"\s*\+\s*encodeURIComponent\((?:rid|requestId)\)\s*(?=[,)])")


def frontend_calls():
    for file in (ROOT / "src/remote_mng/assets/dashboard").glob("*.js"):
        source = file.read_text(encoding="utf-8")
        for match in CALL.finditer(source):
            owner, function, _, literal, concatenated = match.groups()
            prefix = ""
            if function == "api" and not owner:
                prefix = LOCAL_API.get(file.name, "")
            elif function in {"adminCall", "previewChange"}:
                prefix = "admin/"
            elif function in FRONTEND_ACTIONS:
                prefix = FRONTEND_ACTIONS[function]
            elif function == "mutate" and file.name == "workflows.js":
                prefix = "workflows/"
            elif function == "download" and owner is None:
                continue  # download(filename, ...) saves a local Blob
            path = prefix + literal.removeprefix("/ui/api/").split("?")[0]
            path = re.sub(r"\$\{[^}]+\}", "{id}", path)
            if concatenated and (suffix := ENCODED_SUFFIX.match(source, match.end())):
                segment = "{name}" if path in {"targets/", "profiles/"} else "{id}"
                path += segment + suffix[1].split("?")[0]
                if path.endswith("/") and ENCODED_REQUEST.match(source, suffix.end()):
                    path += "{request_id}"
                concatenated = False
            yield file.name, path, bool(concatenated)


def test_frontend_literals_reference_known_business_routes():
    public = {key.split(" ", 1)[1] for key in inventory()}
    calls = list(frontend_calls())
    assert {"admin/target.save", "admin/device_group.move", "testing/run", "workflows/run",
            "agent-runs/preview", "files/transfers",
            "sessions/{id}/commands/{request_id}", "sessions/{id}/exec", "terminal/guide"} <= {
        path for _, path, _ in calls}
    unknown = [(file, path) for file, path, partial in calls
               if path not in public and not (partial and any(p.startswith(path) for p in public))]
    assert not unknown, unknown


async def test_update_adapters_use_only_reviewed_plans_and_explicit_mcp_authorization(tmp_path, monkeypatch, capsys):
    """Stop at the update service boundary. Do not discover releases, install or launch a worker."""
    from mcp.server.mcpserver.exceptions import ToolError

    plan, worker = "a" * 32, "b" * 32
    home = tmp_path / "isolated"
    private = "fake-private-marker"
    receipt = {"id": worker, "state": "queued", "monitor_url": f"http://localhost/update/#token={private}",
               "console_url": f"http://localhost/ui/#token={private}", "token": private}
    results = {
        "check_update": {"id": plan, "state": "ready"},
        "update_status": {"id": worker, "history": [receipt]},
        "start_update": receipt,
        "recover_update": receipt,
    }
    services = {name: AsyncMock(return_value=value) for name, value in results.items()}
    for name, mock in services.items():
        monkeypatch.setattr(updates, name, mock)
    server = mcp_server.create_server(home=home)
    actions = (
        ("update_status", ["status", "--id", worker], {"update_id": worker}, "update_status"),
        ("update_check", ["check", "--repository", "team/repo", "--tag", "v1.2.3"],
         {"repository": "team/repo", "tag": "v1.2.3"}, "check_update"),
        ("update_start", ["--plan-id", plan], {"plan_id": plan}, "start_update"),
        ("update_rollback", ["rollback", "--to-version", "1.2.2"], {"version": "1.2.2"}, "start_update"),
        ("update_recover", ["recover", "--id", worker], {"update_id": worker}, "recover_update"),
    )
    for name, args, fields, service in actions:
        expected = {**fields, **({"rollback": True} if name == "update_rollback" else {})}
        mock = services[service]
        argv = ["--home", str(home), "--json", "update", *args]
        assert await asyncio.to_thread(cli.main, argv) == 0
        printed = capsys.readouterr()
        assert private not in printed.out + printed.err
        assert json.loads(printed.out)["id"] == results[service]["id"]
        mock.assert_awaited_once()
        assert Path(mock.await_args.kwargs["home"]) == home
        assert mock.await_args.kwargs.items() >= expected.items()
        mock.reset_mock()
        params = dict(fields)
        if service in {"start_update", "recover_update"}:
            with pytest.raises(ToolError, match="confirmation_required"):
                await server.call_tool(name, params)
            mock.assert_not_awaited()
            params["confirm_end_sessions"] = True
        result = await server.call_tool(name, params)
        assert result.structured_content["id"] == results[service]["id"]
        assert private not in str(result)
        mock.assert_awaited_once()
        assert mock.await_args.kwargs.items() >= {"home": home, **expected}.items()
        mock.reset_mock()
    with pytest.raises(ToolError):
        await server.call_tool("update_start", {"plan_id": " ", "confirm_end_sessions": True})
    services["start_update"].assert_not_awaited()

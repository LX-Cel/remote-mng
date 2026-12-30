"""Developer configuration and terminal actions cross the real HTTP boundary."""
# ruff: noqa: F811 -- pytest injects the imported fixture by its original name.
import asyncio
import hashlib
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from remote_mng.dashboard import install_dashboard
from remote_mng.errors import RemoteError
from test_transports import ssh_target  # noqa: F401


TOKEN = "console-test-" + "x" * 40
TAB = "developer_tab_abcdefghijklmnop"
OTHER_TAB = "another_tab_abcdefghijklmnop"


class MemoryStore:
    def __init__(self):
        self.records = []

    def put(self, record):
        self.records = [item for item in self.records if item["id"] != record["id"]]
        self.records.append(record)
        return record

    def get(self, id):
        for record in self.records:
            if record["id"] == id:
                return record
        raise RemoteError("not_found", "Unknown record")

    def list(self, kind):
        return [record for record in self.records if record.get("kind") == kind]


class Console:
    def __init__(self):
        self.calls = []

    async def call(self, action, params):
        self.calls.append((action, params))
        return {"revision": "rev-1", "config": {"host": "example.test", "password_env": "DEVICE_PASSWORD",
                "password_ref": "memory:abc:device", "client_keys": ["/home/developer/.ssh/key"]},
                "control_token": "NEVER_EXPOSE_CONTROL", "password": "NEVER_EXPOSE_PASSWORD"}


class Manager:
    def __init__(self, home):
        self.config = SimpleNamespace(home=home)
        self.console = Console()
        self.store = MemoryStore()
        self.calls = []
        self.owner = None
        self.token = None
        self.counter = 0
        self.expired = False
        self.steps = {}

    async def dispatch(self, method, params):
        self.calls.append((method, params))
        return {"target": params["target"], "plan_id": "plan-1", "applied": params.get("apply", False)}

    def session_get(self, id):
        return {"id": id, "kind": "session", "state": "open", "controller": self.owner,
                "controlled": bool(self.token), "control_token": self.token,
                "control_state": "developer" if self.owner else "released"}

    async def session_open(self, **params):
        self.calls.append(("session.open", params))
        self.owner, self.token = params.get("controller", "agent"), "INITIAL_OPEN_CONTROL_SECRET"
        return self.session_get("session-1")

    async def session_claim(self, id, force=False, controller="agent", lease_seconds=None):
        if self.token and not force:
            raise RemoteError("session_busy", "Explicit takeover is required")
        self.counter += 1
        self.owner, self.token = controller, "SERVER_CONTROL_SECRET_" + str(self.counter)
        self.expired = False
        self.calls.append(("session.claim", {"controller": controller, "lease_seconds": lease_seconds}))
        return {**self.session_get(id), "control_token": self.token}

    async def session_heartbeat(self, id, control_token, lease_seconds=30):
        if self.expired:
            raise RemoteError("control_expired", "Reclaim the expired session")
        if control_token != self.token:
            raise RemoteError("control_required", "The previous owner has lost control")
        return self.session_get(id)

    async def session_release(self, id, control_token, resume=True):
        await self.session_heartbeat(id, control_token)
        self.calls.append(("session.release", {"resume": resume}))
        self.owner = self.token = None
        return {"id": id, "released": True}

    async def session_step(self, id, data, control_token, request_id, **params):
        if request_id not in self.steps:
            self.calls.append(("session.step", {"data": data, "request_id": request_id, **params}))
            self.steps[request_id] = {"id": id, "request_id": request_id, "written": True,
                                     "outcome": "unknown", "input": "[REDACTED]" if params["sensitive"] else data,
                                     "control_token": control_token}
        return self.steps[request_id]

    async def session_write(self, id, data, control_token, request_id=None, **params):
        return await self.session_step(id, data, control_token, request_id, pattern=None, **params)

    async def session_interrupt(self, id, control_token, request_id=None):
        self.calls.append(("session.interrupt", {"request_id": request_id}))
        return {"id": id, "outcome": "interrupt_sent"}

    async def session_close(self, id, control_token):
        self.calls.append(("session.close", {}))
        return {"id": id, "state": "closed"}

    async def session_leave(self, id, control_token):
        self.calls.append(("session.leave", {}))
        return {"id": id, "outcome": "unknown"}

    async def session_resize(self, id, control_token, cols, rows):
        self.calls.append(("session.resize", {"cols": cols, "rows": rows}))
        return {"id": id, "cols": cols, "rows": rows}


@pytest.fixture
async def console(tmp_path):
    manager = Manager(tmp_path)
    app = web.Application()
    install_dashboard(app, manager, TOKEN, lambda: {})
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        yield client, manager


def headers(client, *, tab=TAB, origin=True):
    return {"Authorization": "Bearer " + TOKEN, "X-RMG-Controller": tab,
            **({"Origin": str(client.make_url("/")).rstrip("/")} if origin else {})}


async def post(console, path, body=None, *, tab=TAB):
    client, _ = console
    return await client.post("/ui/api/" + path, headers=headers(client, tab=tab), json=body or {})


def reviewed_open(manager, request_id):
    binding = ({"target_generation": "test-generation", "target_config_fingerprint": "test-fingerprint"}
               if isinstance(manager, Manager) else manager.target_check_binding("lab"))
    return {"target": "lab", "request_id": request_id, **{"expected_" + key: value for key, value in binding.items()}}


async def take(console, *, tab=TAB, force=False):
    return await post(console, "sessions/session-1/claim", {"force": force}, tab=tab)


async def test_admin_state_keeps_editable_credential_references_without_secrets(console):
    client, manager = console
    response = await client.get("/ui/api/admin", headers=headers(client))
    assert response.status == 200
    value = (await response.json())["result"]
    assert value["config"]["password_env"] == "DEVICE_PASSWORD"
    assert value["config"]["password_ref"] == "memory:abc:device"
    assert value["config"]["client_keys"] == ["/home/developer/.ssh/key"]
    assert "NEVER_EXPOSE" not in await response.text()
    assert manager.console.calls == [("state", {})]
    assert manager.calls == []


async def test_configuration_preview_and_apply_use_shared_admin_and_audit_no_values(console):
    _, manager = console
    params = {"name": "lab", "patch": {"password_ref": "memory:abc:device"},
              "expected_revision": "rev-1", "dry_run": True}
    response = await post(console, "admin/target.patch", params)
    assert response.status == 200
    assert manager.console.calls == [("target.patch", params)]
    audit = manager.store.list("console_audit")[-1]
    assert audit["action"] == "target.patch" and audit["name"] == "lab"
    assert "memory:abc:device" not in str(audit)


async def test_credential_value_is_never_returned_or_audited(console):
    _, manager = console
    response = await post(console, "admin/credential.set", {"name": "lab", "value": "VERY_PRIVATE_CREDENTIAL"})
    assert response.status == 200
    assert "VERY_PRIVATE" not in await response.text()
    assert "VERY_PRIVATE" not in str(manager.store.records)


@pytest.mark.parametrize("action,body,status", [
    ("exec.start", {"command": "rm -rf /"}, 404),
    ("target.patch", {"name": "lab", "rpc_method": "exec.start"}, 400),
    ("settings.patch", {"patch": {}, "url": "https://evil.test"}, 400),
])
async def test_admin_is_an_explicit_allowlist_not_a_generic_rpc(console, action, body, status):
    _, manager = console
    response = await post(console, "admin/" + action, body)
    assert response.status == status
    assert manager.console.calls == []
    assert manager.calls == []


async def test_admin_mutations_require_same_origin_and_auth(console):
    client, manager = console
    path = "/ui/api/admin/target.delete"
    assert (await client.post(path, headers=headers(client, origin=False), json={})).status == 403
    assert (await client.post(path, headers={"Origin": str(client.make_url("/")).rstrip("/")}, json={})).status == 401
    assert manager.console.calls == []


async def test_agent_connections_are_local_and_bound_to_this_console(console, tmp_path_factory, monkeypatch):
    client, manager = console
    profile = tmp_path_factory.mktemp("personal profile")
    monkeypatch.setenv("HOME", str(profile))
    monkeypatch.setenv("USERPROFILE", str(profile))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(profile / ".claude"))
    path = "/ui/api/agent-integrations"
    assert (await client.get(path)).status == 401
    assert (await client.post(path + "/connect", headers=headers(client, origin=False),
                              json={"host": "codex"})).status == 403
    assert (await client.post(path + "/connect", headers=headers(client),
                              json={"host": "codex", "home": str(profile)})).status == 400
    assert not (profile / ".agents").exists()

    response = await client.post(path + "/connect", headers=headers(client), json={"host": "codex"})
    assert response.status == 200, await response.text()
    result = (await response.json())["result"]
    assert result["home"] == str(manager.config.home.resolve())
    hosts = {agent["id"]: agent for agent in result["agents"]}
    assert hosts["codex"]["state"] == "configured"
    assert hosts["codex"]["bound_home"] == result["home"]
    assert hosts["claude-code"]["state"] == "not_connected"
    mcp = json.loads(result["mcp_config"])["mcpServers"]["remote-mng"]
    assert mcp["args"][-3:] == ["--home", result["home"], "mcp"]
    assert TOKEN not in result["instructions"] and TOKEN not in result["mcp_config"]

    response = await client.post(path + "/disconnect", headers=headers(client), json={"host": "codex"})
    assert response.status == 200, await response.text()
    assert all(agent["state"] == "not_connected" for agent in (await response.json())["result"]["agents"])
    assert manager.calls == []


async def test_custom_agent_skill_preview_and_recorded_destination(console, tmp_path_factory, monkeypatch):
    client, manager = console
    profile = tmp_path_factory.mktemp("custom profile")
    for key in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(key, str(profile))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(profile / ".claude"))
    parent = profile / "Other Agent" / "skills"
    file = parent / "remote-mng" / "SKILL.md"
    payload = {"host": "custom", "skill_dir": str(parent)}
    endpoint = "/ui/api/agent-integrations"

    rejected = await client.post(endpoint + "/preview", headers=headers(client, origin=False), json=payload)
    assert rejected.status == 403
    reviewed = await client.post(endpoint + "/preview", headers=headers(client), json=payload)
    assert reviewed.status == 200, await reviewed.text()
    assert (await reviewed.json())["result"] == {"skills_dir": str(parent), "skill_file": str(file)}
    assert not parent.exists()

    installed = await client.post(endpoint + "/connect", headers=headers(client), json=payload)
    assert installed.status == 200, await installed.text()
    first = next(agent for agent in (await installed.json())["result"]["agents"] if agent["kind"] == "custom")
    assert first["id"].startswith("custom-") and first["state"] == "configured"
    assert first["bound_home"] == str(manager.config.home)
    assert first["skills_dir"] == str(parent) and file.is_file()

    repaired = await client.post(endpoint + "/connect", headers=headers(client), json={"host": first["id"]})
    assert repaired.status == 200, await repaired.text()
    detached = await client.post(endpoint + "/disconnect", headers=headers(client), json={"host": first["id"]})
    assert detached.status == 200, await detached.text()
    assert not file.exists() and manager.calls == []


@pytest.mark.parametrize("action,body", [
    ("vault.setup", {"passphrase": "SYNTHETIC_VAULT_SECRET"}),
    ("vault.unlock", {"passphrase": "SYNTHETIC_VAULT_SECRET"}),
    ("vault.lock", {}),
    ("target.password.save", {"name": "lab", "password": "SYNTHETIC_DEVICE_SECRET",
                              "remember_password": True, "expected_revision": "rev-1", "dry_run": False}),
])
async def test_password_management_actions_require_authorization_and_matching_origin(console, action, body):
    client, manager = console
    path = "/ui/api/admin/" + action
    assert (await client.post(path, headers=headers(client, origin=False), json=body)).status == 403
    assert (await client.post(path, headers={**headers(client), "Origin": "https://other.example"}, json=body)).status == 403
    assert (await client.post(path, headers={"Origin": str(client.make_url("/")).rstrip("/")}, json=body)).status == 401
    assert (await client.post(path, headers={**headers(client), "Authorization": "Bearer wrong-token"}, json=body)).status == 401
    assert manager.console.calls == []
    assert manager.store.records == []


@pytest.mark.parametrize("action,body", [
    ("vault.setup", {"passphrase": "SYNTHETIC_VAULT_SECRET", "backend": "arbitrary"}),
    ("vault.unlock", {"passphrase": "SYNTHETIC_VAULT_SECRET", "path": "/other/vault"}),
    ("vault.lock", {"passphrase": "UNEXPECTED_SECRET"}),
    ("target.password.save", {"name": "lab", "password": "SYNTHETIC_DEVICE_SECRET", "config": {"host": "other"}}),
])
async def test_password_management_allowlist_rejects_unrelated_fields_before_dispatch(console, action, body):
    _, manager = console
    response = await post(console, "admin/" + action, body)
    assert response.status == 400
    assert manager.console.calls == []


@pytest.mark.parametrize("text", ['{"name":"first","name":"last"}', '{"config":{"timeout":NaN}}', '[]'])
async def test_console_rejects_ambiguous_json(console, text):
    client, manager = console
    response = await client.post("/ui/api/admin/target.create", headers=headers(client), data=text)
    assert response.status == 400
    assert manager.console.calls == []


async def test_console_bounds_request_body(console):
    client, manager = console
    response = await client.post("/ui/api/admin/target.create", headers=headers(client), data="x" * 300000)
    assert response.status == 413
    assert manager.console.calls == []


async def test_helper_install_explicit_and_cleanup_requires_reviewed_plan(console):
    _, manager = console
    assert (await post(console, "targets/lab/helper/install")).status == 200
    assert manager.calls == [("job.install", {"target": "lab"})]
    manager.calls.clear()
    assert (await post(console, "targets/lab/helper/cleanup", {"job_ids": ["job-1"], "apply": True})).status == 400
    assert manager.calls == []
    body = {"job_ids": ["job-1"], "apply": False}
    assert (await post(console, "targets/lab/helper/cleanup", body)).status == 200
    assert manager.calls[-1] == ("job.cleanup", {**body, "target": "lab"})


async def test_terminal_control_is_per_tab_and_tokens_remain_on_server(console):
    client, manager = console
    response = await take(console)
    assert response.status == 200
    assert "SERVER_CONTROL" not in await response.text()
    assert manager.calls[-1][1] == {"controller": "developer:" + TAB, "lease_seconds": 30}
    body = {"data": "help", "request_id": "request-1"}
    assert (await post(console, "sessions/session-1/write", body, tab=OTHER_TAB)).status == 400
    assert not any(method == "session.step" for method, _ in manager.calls)
    assert (await post(console, "sessions/session-1/write", body)).status == 200
    state = await client.get("/ui/api/sessions/session-1", headers=headers(client))
    assert "SERVER_CONTROL" not in await state.text()


async def test_expired_lease_and_takeover_reject_stale_tab(console):
    _, manager = console
    await take(console)
    manager.expired = True
    body = {"data": "run", "request_id": "request-1"}
    response = await post(console, "sessions/session-1/write", body)
    assert (await response.json())["error"]["code"] == "control_expired"
    await take(console, tab=OTHER_TAB, force=True)
    response = await post(console, "sessions/session-1/write", body)
    assert (await response.json())["error"]["code"] == "control_required"
    assert not any(method == "session.step" for method, _ in manager.calls)


async def test_input_retries_are_idempotent_and_unobserved_result_is_unknown(console):
    _, manager = console
    await take(console)
    body = {"data": "deploy", "request_id": "request-1", "sensitive": True}
    first = await post(console, "sessions/session-1/write", body)
    second = await post(console, "sessions/session-1/write", body)
    assert (await first.json())["result"]["outcome"] == "unknown"
    assert (await second.json())["result"]["input"] == "[REDACTED]"
    sends = [params for method, params in manager.calls if method == "session.step"]
    assert len(sends) == 1
    assert sends[0]["pattern"] is None and sends[0]["request_id"] == "request-1"
    assert "deploy" not in str(manager.store.records)


async def test_interrupt_retries_do_not_send_second_control_character(console):
    _, manager = console
    await take(console)
    for _ in range(2):
        response = await post(console, "sessions/session-1/interrupt", {"request_id": "interrupt-1"})
        assert response.status == 200
    assert [params for method, params in manager.calls if method == "session.interrupt"] == [{"request_id": "interrupt-1"}]


async def test_abandon_does_not_resume_agent_but_explicit_handback_does(console):
    _, manager = console
    await take(console)
    assert (await post(console, "sessions/session-1/release", {"abandon": True})).status == 200
    assert manager.calls[-1] == ("session.release", {"resume": False})
    assert (await post(console, "sessions/session-1/heartbeat")).status == 400
    await take(console)
    assert (await post(console, "sessions/session-1/release")).status == 200
    assert manager.calls[-1] == ("session.release", {"resume": True})


async def test_profile_test_opens_saved_profile_and_transfers_ownership(console):
    _, manager = console
    response = await post(console, "profiles/test-console/test", reviewed_open(manager, "profile-open-1"))
    assert response.status == 200
    assert manager.calls[0] == ("session.open", {"target": "lab", "profile": "test-console",
                              "controller": "developer:" + TAB, "lease_seconds": 120,
                              "expected_target_generation": "test-generation", "expected_target_config_fingerprint": "test-fingerprint"})
    assert manager.owner == "developer:" + TAB
    assert "SECRET" not in await response.text()


async def test_opening_retries_observe_original_session_without_taking_it_back(console):
    _, manager = console
    body = reviewed_open(manager, "open-1")
    original = await post(console, "sessions/open", body)
    assert original.status == 200
    assert (await take(console, tab=OTHER_TAB, force=True)).status == 200
    again = await post(console, "sessions/open", body)
    assert again.status == 200
    assert (await again.json())["result"]["controller"] == "developer:" + OTHER_TAB
    assert sum(method == "session.open" for method, _ in manager.calls) == 1
    assert (await post(console, "sessions/session-1/write", {"data": "do-not-send", "request_id": "1"})).status == 400
    conflict = await post(console, "sessions/open", {**body, "target": "different-device"})
    assert (await conflict.json())["error"]["code"] == "request_conflict"


async def test_simultaneous_opening_requests_share_one_background_attempt(console):
    client, manager = console
    entered, finish = asyncio.Event(), asyncio.Event()
    original = manager.session_open

    async def slow_open(**params):
        entered.set()
        await finish.wait()
        return await original(**params)

    manager.session_open = slow_open
    body = reviewed_open(manager, "same-open")
    first = asyncio.create_task(post(console, "sessions/open", body))
    await asyncio.wait_for(entered.wait(), 2)
    receipt = await client.get("/ui/api/sessions/open/requests/same-open", headers=headers(client))
    assert (await receipt.json())["result"]["request_state"] == "pending"
    second = asyncio.create_task(post(console, "sessions/open", body))
    finish.set()
    results = await asyncio.gather(first, second)
    assert all(result.status == 200 for result in results)
    assert len(manager.store.list("console_open_request")) == 1
    assert sum(method == "session.open" for method, _ in manager.calls) == 1


async def test_lost_opening_response_does_not_cancel_or_repeat_background_entry(console):
    _, manager = console
    entered, finish = asyncio.Event(), asyncio.Event()
    original = manager.session_open

    async def slow_open(**params):
        entered.set()
        await finish.wait()
        return await original(**params)

    manager.session_open = slow_open
    body = reviewed_open(manager, "lost-response-open")
    first = asyncio.create_task(post(console, "sessions/open", body))
    await asyncio.wait_for(entered.wait(), 2)
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)
    finish.set()
    second = await asyncio.wait_for(post(console, "sessions/open", body), 2)
    assert second.status == 200, await second.text()
    assert sum(method == "session.open" for method, _ in manager.calls) == 1


async def test_restarted_unknown_opening_intent_is_not_replayed(console):
    _, manager = console
    body = {"target": "lab", "request_id": "before-restart"}
    identifier = "console-open-" + hashlib.sha256(f"{TAB}\0before-restart".encode()).hexdigest()[:40]
    fingerprint = hashlib.sha256(json.dumps({"target": "lab"}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    manager.store.put({"id": identifier, "kind": "console_open_request", "state": "unknown",
                       "request_fingerprint": fingerprint, "request_id": "before-restart"})
    result = await post(console, "sessions/open", body)
    assert result.status == 200
    assert (await result.json())["result"]["outcome"] == "unknown"
    assert manager.calls == []


async def test_failed_opening_preserves_the_error_without_retrying(console):
    _, manager = console
    attempts = []

    async def fail(**params):
        attempts.append(params)
        raise RemoteError("ssh_auth_failed", "SSH authentication failed", {"stage": "authentication"})

    manager.session_open = fail
    body = reviewed_open(manager, "failed-open")
    for _ in range(2):
        result = await post(console, "sessions/open", body)
        assert result.status == 400
        error = (await result.json())["error"]
        assert error["code"] == "ssh_auth_failed"
        assert error["details"]["stage"] == "authentication"
    assert len(attempts) == 1


async def test_fresh_unbound_open_rejects_before_dispatch_and_can_be_looked_up(console):
    client, manager = console
    body = {"target": "lab", "command": "must-not-send", "request_id": "unreviewed"}
    result = await post(console, "sessions/open", body)
    error = (await result.json())["error"]
    assert error["code"] == "target_binding_changed"
    assert error["details"]["open_outcome"] == "not_started"
    lookup = await client.get("/ui/api/sessions/open/requests/unreviewed", headers=headers(client))
    assert (await lookup.json())["error"] == error
    assert manager.calls == []


async def test_stale_open_returns_recoverable_refusal_before_transport(real_console, monkeypatch):
    client, manager, target = real_console
    manager.config.put("lab", target)
    body = {**reviewed_open(manager, "changed"), "command": "only-old-target"}
    manager.config.put("lab", {**target, "port": 1})
    transport = AsyncMock()
    monkeypatch.setattr("remote_mng.transports.open_terminal", transport)
    result = await post((client, manager), "sessions/open", body)
    lookup = await client.get("/ui/api/sessions/open/requests/changed", headers=headers(client))
    error = (await result.json())["error"]
    assert error["code"] == "target_binding_changed"
    assert error["details"]["open_outcome"] == "not_started"
    assert (await lookup.json())["error"] == error
    transport.assert_not_awaited()


async def test_console_cannot_control_during_update_maintenance(console):
    _, manager = console
    manager.maintenance = True
    response = await take(console)
    assert response.status == 400
    assert (await response.json())["error"]["code"] == "update_in_progress"
    assert manager.calls == []


async def test_controller_and_terminal_values_are_validated_before_input(console):
    _, manager = console
    assert (await take(console, tab="short")).status == 400
    await take(console)
    for action, body in [("write", {"data": "help"}), ("resize", {"cols": True, "rows": 24}),
                         ("write", {"data": "run", "request_id": "1", "pattern": "$", "timeout": 60})]:
        assert (await post(console, "sessions/session-1/" + action, body)).status == 400
    assert not any(method in {"session.step", "session.resize"} for method, _ in manager.calls)


@pytest.fixture
async def real_console(tmp_path, ssh_target, monkeypatch):
    from remote_mng.core import Manager as RealManager
    from remote_mng import diagnostics

    async def local_doctor(home):
        return {"scope": "local", "remote_checked": False, "network_checked": False}

    monkeypatch.setattr(diagnostics, "local_doctor", local_doctor)
    instance = RealManager(tmp_path / "manager")
    target, _ = ssh_target
    app = web.Application()
    install_dashboard(app, instance, TOKEN, lambda: {"running": True})
    try:
        async with TestClient(TestServer(app, host="127.0.0.1")) as client:
            yield client, instance, target
    finally:
        await instance.close()


async def test_device_package_routes_require_review_and_protect_credentials(real_console, monkeypatch):
    from remote_mng import transports

    client, manager, _ = real_console
    async def unexpected_connection(*args, **kwargs):
        pytest.fail("Device package actions must not open a remote connection")
    monkeypatch.setattr(transports, "connect_ssh", unexpected_connection)
    await manager.dispatch("target.put", {"name": "build", "config": {
        "host": "127.0.0.1", "port": 22062, "username": "builder", "password_env": "LOCAL_BOARD_PASSWORD"}
    })
    prefix = "/ui/api/device-packages/"
    request = {"names": ["build"]}
    assert (await client.post(prefix + "export", headers={"Origin": headers(client)["Origin"]}, json=request)).status == 401
    untrusted = await client.post(prefix + "export", headers=headers(client, origin=False), json=request)
    assert untrusted.status == 403
    response = await client.post(prefix + "export", headers=headers(client), json=request)
    assert response.status == 200, await response.text()
    package = (await response.json())["result"]["package"]
    assert "LOCAL_BOARD_PASSWORD" not in json.dumps(package)
    assert package["devices"][0]["requirements"] == [{"route": "target", "kind": "password"}]

    selection = {"package": package, "renames": {"build": "build-copy"}}
    response = await client.post(prefix + "preview", headers=headers(client), json=selection)
    assert response.status == 200, await response.text()
    reviewed = (await response.json())["result"]
    assert reviewed["counts"]["new"] == 1 and "build-copy" not in manager.config.read()["targets"]
    params = {**selection, "plan_id": reviewed["plan_id"], "request_id": "reviewed-copy"}
    response = await client.post(prefix + "import", headers=headers(client), json=params)
    assert response.status == 200, await response.text()
    receipt = (await response.json())["result"]
    assert receipt["state"] == "succeeded" and receipt["imported"] == ["build-copy"]
    response = await client.post(prefix + "import", headers=headers(client), json=params)
    assert (await response.json())["result"] == receipt
    current = await state(real_console)
    imported = next(target for target in current["targets"] if target["name"] == "build-copy")
    assert imported["import_requirements"] == [{"route": "target", "kind": "password"}]
    assert manager.config.read()["targets"]["build"]["password_env"] == "LOCAL_BOARD_PASSWORD"


async def state(real_console):
    client, _, _ = real_console
    response = await client.get("/ui/api/admin", headers=headers(client))
    assert response.status == 200, await response.text()
    return (await response.json())["result"]


async def test_local_identity_matches_agent_and_rejects_selection_after_account_change(real_console):
    client, manager, target = real_console
    manager.config.put("lab", target)
    path = "targets/lab/environment"

    async def read():
        response = await client.get("/ui/api/" + path, headers=headers(client))
        assert response.status == 200, await response.text()
        value = (await response.json())["result"]
        assert value == await manager.dispatch("target.environment", {"target": "lab"})
        return value

    before = await read()
    assert before["environment"]["declared_profile"] == "auto"
    selection = {"profile": "hi1712-openubmc", "expected_target_generation": before["target_generation"],
                 "expected_target_config_fingerprint": before["target_config_fingerprint"]}
    response = await post((client, manager), path, selection)
    assert response.status == 200, await response.text()
    assert (await response.json())["result"] == await read()
    assert (await read())["environment"]["chip"] == {"value": "Hi1712", "source": "user"}
    manager.config.put("lab", {**target, "username": "changed-account"})
    stale = await post((client, manager), path, selection)
    assert stale.status == 400
    assert (await stale.json())["error"]["code"] == "target_binding_changed"
    assert (await read())["environment"]["declared_profile"] == "auto"


async def test_inspection_and_overview_share_agent_identity_with_field_provenance(real_console, monkeypatch):
    from remote_mng.target_environment import shell_observations

    client, manager, _ = real_console
    manager.config.put("lab", {"host": "127.0.0.1", "protocol": "telnet", "shell": "posix"})
    connection = AsyncMock(return_value=({"connected": True}, None))
    monkeypatch.setattr(manager, "open_check_connection", connection)
    sample = {"shell": "posix", "linux": True, "release_file": "/etc/os-release", "release_ID": "openEuler",
              "release_VERSION_ID": "24.03", "release_ID_LIKE": "fedora rhel", "missing_tools": [],
              "helper_present": False, "openubmc_mdbctl": "true", "openubmc_bmc_upgrade": "true",
              "compatible_chip": "hi1712", "architecture": "aarch64"}
    monkeypatch.setattr("remote_mng.diagnostics.JobClient.environment", AsyncMock(return_value={
        **sample, "environment_observations": shell_observations(sample)}))
    check = await post((client, manager), "targets/lab/check")
    assert check.status == 200, await check.text()
    rpc = (await manager.dispatch("target.environment", {"target": "lab"}))["environment"]
    assert (await check.json())["result"]["environment"] == rpc
    assert rpc["profile"] == "hi1712-openubmc" and rpc["os_family"]["value"] == ["fedora", "rhel"]
    assert rpc["architecture"] == {"value": "aarch64", "source": "uname_m"}
    overview = await client.get("/ui/api/overview", headers=headers(client))
    assert overview.status == 200
    targets = (await overview.json())["result"]["targets"]
    assert next(item for item in targets if item["name"] == "lab")["inspection"]["environment"] == rpc
    connection.assert_awaited_once()


async def test_prepare_uses_only_tab_lease_and_original_receipt_is_queryable_by_observers(console, monkeypatch):
    client, manager = console
    path = "sessions/session-1/"
    body = {"request_id": "prep-1", "tools": ["mdbctl"]}
    receipt = {"session_id": "session-1", "request_id": "prep-1", "state": "succeeded", "current": True,
               "profile_load": "loaded_this_session", "tools": {"mdbctl": {"startup": "verified"}}}
    calls = []

    async def prepare(**kwargs):
        calls.append(kwargs)
        return {**receipt, "control_token": manager.token}

    def lookup(id, request_id):
        assert (id, request_id) == ("session-1", "prep-1")
        return {**receipt, "current": False, "control_token": manager.token}

    monkeypatch.setattr(manager, "session_prepare", prepare, raising=False)
    monkeypatch.setattr(manager, "session_prepare_get", lookup, raising=False)
    assert (await take(console)).status == 200
    for args, tab in [(body, OTHER_TAB), ({**body, "control_token": "fake"}, TAB),
                      ({**body, "command": "unexpected"}, TAB), ({"tools": ["mdbctl"]}, TAB)]:
        assert (await post(console, path + "prepare", args, tab=tab)).status == 400
    assert (await post(console, path + "shell-enable", {"confirm_posix": False})).status == 400
    assert calls == []
    prepared = await post(console, path + "prepare", body)
    assert prepared.status == 200, await prepared.text()
    assert (await prepared.json())["result"] == receipt
    assert calls == [{**body, "id": "session-1", "control_token": manager.token}]
    manager.expired = True
    assert (await post(console, path + "prepare", body)).status == 400
    got = await client.get("/ui/api/" + path + "preparations/prep-1", headers=headers(client, tab=OTHER_TAB))
    assert got.status == 200
    assert (await got.json())["result"] == {**receipt, "current": False}
    assert len(calls) == 1


async def test_prepare_resume_only_accepts_an_existing_resumable_receipt_and_its_tools(console, monkeypatch):
    client, manager = console
    path = "sessions/session-1/"
    calls = []
    receipt = {"session_id": "session-1", "request_id": "r1", "state": "unknown",
               "reason": "observation_timeout", "tools": {"mdbctl": {"startup": "not_checked"}}}

    def lookup(id, request_id):
        assert id == "session-1"
        if request_id != "r1":
            raise RemoteError("not_found", "Unknown prepare request")
        return receipt

    async def resume(**params):
        calls.append(params)
        return {**receipt, "state": "succeeded"}

    monkeypatch.setattr(manager, "session_prepare_get", lookup, raising=False)
    monkeypatch.setattr(manager, "session_prepare", resume, raising=False)
    await take(console)
    body = {"request_id": "r1"}
    assert (await post(console, path + "prepare-resume", body)).status == 400
    assert (await post(console, path + "prepare-resume", {"request_id": "different"})).status == 404
    receipt["resume_action"] = {"method": "session.prepare", "params": {
        "id": "session-1", "tools": ["mdbctl"], "request_id": "r1"}}
    assert (await post(console, path + "prepare-resume", body, tab=OTHER_TAB)).status == 400
    assert (await post(console, path + "prepare-resume", {**body, "tools": ["ipmitool"]})).status == 400
    assert (await client.get("/ui/api/" + path + "preparations/r1", headers=headers(client, tab=OTHER_TAB))).status == 200
    assert calls == []
    finished = await post(console, path + "prepare-resume", body)
    assert finished.status == 200
    assert calls == [{"id": "session-1", "request_id": "r1", "tools": ["mdbctl"], "control_token": manager.token}]


async def test_real_http_legacy_telnet_auto_repair_preserves_login_then_checks_bound_health(real_console, monkeypatch):
    """Use the exact browser requests across auth, field allowlists and manager."""
    from remote_mng.jobs import JobClient

    client, manager, _ = real_console
    original = {"protocol": "telnet", "host": "127.0.0.1", "port": 23, "shell": "unknown",
                "password_env": "TELNET_DEVICE_PASSWORD",
                "login_steps": [{"expect": "Password: ", "send_env": "TELNET_DEVICE_PASSWORD"}],
                "transfer": {"host": "127.0.0.1", "port": 22, "username": "Administrator",
                             "password_env": "SSH_TRANSFER_PASSWORD"}}
    manager.config.put("legacy", original)
    console = (client, manager)
    before = await state(real_console)
    target = next(item for item in before["targets"] if item["name"] == "legacy")
    saved_config = manager.config.target("legacy")
    params = {"name": "legacy", "patch": {"shell": "auto"}, "expected_revision": before["revision"],
              "expected_target_generation": target["target_generation"], "dry_run": True}
    health_calls = []

    async def health(self):
        health_calls.append(dict(self.target))
        assert self.target["shell"] == "auto"
        return {"protocol": 1, "supported": True, "storage_protocol": 1,
                "free_bytes": 20000000, "used_bytes": 100, "space_ready": True}

    monkeypatch.setattr(JobClient, "health", health)
    preview = await post(console, "admin/target.patch", params)
    assert preview.status == 200, await preview.text()
    assert (await preview.json())["result"]["config"]["shell"] == "auto"
    assert manager.config.target("legacy") == saved_config
    assert health_calls == []
    applied = await post(console, "admin/target.patch", {**params, "dry_run": False})
    assert applied.status == 200, await applied.text()
    after = await state(real_console)
    updated = next(item for item in after["targets"] if item["name"] == "legacy")
    assert manager.config.target("legacy") == {**saved_config, "shell": "auto"}
    assert updated["target_generation"] == target["target_generation"]
    assert after["revision"] == (await applied.json())["result"]["revision"]
    assert after["revision"] != before["revision"]
    # The health call must bind to the just-applied state, not the old revision.
    checked = await post(console, "targets/legacy/health", {"expected_revision": after["revision"],
                         "expected_target_generation": updated["target_generation"]})
    assert checked.status == 200, await checked.text()
    result = (await checked.json())["result"]
    assert result["space_ready"] is True
    assert result["target_generation"] == updated["target_generation"]
    assert result["target_config_fingerprint"] == updated["target_config_fingerprint"]
    assert len(health_calls) == 1
    stale = await post(console, "targets/legacy/health", {"expected_revision": before["revision"],
                       "expected_target_generation": target["target_generation"]})
    assert stale.status == 400
    assert (await stale.json())["error"]["code"] == "config_conflict"
    assert len(health_calls) == 1


async def test_real_http_remember_existing_login_can_recover_across_lost_responses(real_console):
    client, manager, target = real_console
    console = (client, manager)
    await manager.console.call("vault.setup", {"passphrase": "fixture only temporary vault"})
    original = await manager.console.call("target.save", {
        "mode": "create", "name": "login", "config": target, "password": "fixture-only-login",
        "expected_revision": (await state(real_console))["revision"], "dry_run": False})
    lookup = {"name": "login", "request_id": "remember-http"}
    body = {**lookup, "remember_password": True, "expected_revision": original["revision"], "dry_run": False,
            "expected_credential_revision": (await state(real_console))["credential_revision"],
            "expected_target_generation": original["target_generation"],
            "expected_target_config_fingerprint": original["target_config_fingerprint"]}
    first = await post(console, "admin/target.password.save", body)
    assert first.status == 200
    receipt = await post(console, "admin/target.password.status", lookup)
    result = (await receipt.json())["result"]
    assert result["state"] == "succeeded" and result["request_id"] == lookup["request_id"]
    again = await post(console, "admin/target.password.save", body)
    assert result == (await first.json())["result"] == (await again.json())["result"]
    assert "fixture-only-login" not in await receipt.text()
    assert (await manager.dispatch("vault.status", {}))["entry_count"] == 1


async def test_real_http_saved_password_setup_quick_update_lock_and_single_unlock(real_console):
    """The browser API shares the real vault and never serializes supplied secrets."""
    client, manager, target = real_console
    console = (client, manager)
    secrets = ["HTTP_VAULT_SECRET_937284", "HTTP_FIRST_DEVICE_SECRET_58264",
               "HTTP_SECOND_DEVICE_SECRET_12648", "HTTP_UPDATED_DEVICE_SECRET_29375"]
    observed = []

    async def request(action, body=None):
        response = await post(console, "admin/" + action, body)
        text = await response.text()
        observed.append(text)
        assert response.status == 200, text
        return (await response.json())["result"]

    initial = await state(real_console)
    assert initial["vault"]["state"] == "unconfigured"
    ready = await request("vault.setup", {"passphrase": secrets[0]})
    assert ready["state"] == "ready" and ready["backend"] == "passphrase"
    for name, password in zip(("first", "second"), secrets[1:3]):
        current = await state(real_console)
        body = {"name": name, "mode": "create", "config": target, "password": password,
                "remember_password": True, "expected_revision": current["revision"], "dry_run": False}
        saved = await request("target.save", body)
        assert saved["config"]["password_ref"].startswith("vault:")

    before_update = await state(real_console)
    first_before = next(item for item in before_update["targets"] if item["name"] == "first")["config"]
    password_body = {"name": "first", "password": secrets[3], "remember_password": True,
                     "expected_revision": before_update["revision"], "dry_run": True}
    await request("target.password.save", password_body)
    assert manager.config.target("first")["password_ref"] == first_before["password_ref"]
    rejected = await post(console, "admin/target.password.save", {**password_body, "dry_run": False})
    assert (await rejected.json())["error"]["code"] == "invalid_params"
    assert manager.config.target("first")["password_ref"] == first_before["password_ref"]
    first = next(item for item in before_update["targets"] if item["name"] == "first")
    updated = await request("target.password.save", {
        **password_body, "dry_run": False, "expected_target_generation": first["target_generation"],
        "expected_target_config_fingerprint": first["target_config_fingerprint"]})
    assert updated["password_updated"] is True
    after_update = manager.config.target("first")
    assert after_update["password_ref"] != first_before["password_ref"]
    assert {key: value for key, value in after_update.items() if key != "password_ref"} == {
        key: value for key, value in first_before.items() if key != "password_ref"}

    locked = await request("vault.lock")
    assert locked["state"] == "locked"
    locked_state = await state(real_console)
    assert {item["authentication"]["state"] for item in locked_state["targets"]} == {"locked"}
    assert all(not ref["available"] for item in locked_state["targets"] for ref in item["authentication"]["references"])
    # A single global unlock restores both devices; their passwords are not re-entered.
    unlocked = await request("vault.unlock", {"passphrase": secrets[0]})
    assert unlocked["state"] == "ready"
    unlocked_state = await state(real_console)
    assert {item["authentication"]["state"] for item in unlocked_state["targets"]} == {"ready"}
    exported = await request("config.export")
    assert exported["includes_credentials"] is False
    audit = manager.store.list("console_audit")
    assert {"vault.setup", "vault.lock", "vault.unlock", "target.password.save"} <= {item["action"] for item in audit}
    evidence = "\n".join(observed) + json.dumps([locked_state, unlocked_state, exported, audit]) + manager.config.path.read_text(encoding="utf-8")
    assert all(secret not in evidence for secret in secrets)


async def test_real_http_delete_only_one_reviewed_credential_version(real_console):
    client, manager, _ = real_console
    console = (client, manager)
    response = await post(console, "admin/vault.setup", {"passphrase": "SYNTHETIC_TEST_PASSPHRASE"})
    assert response.status == 200
    vault = manager.console.administration.vault
    old, new = [vault.set("lab", value, "persistent")["reference"] for value in ("old", "new")]
    snapshot = await state(real_console)
    reviewed = {"name": old, "expected_revision": snapshot["credential_revision"], "confirmed": True}
    for invalid in ({"name": old}, {**reviewed, "name": "lab"}, {**reviewed, "confirmed": False},
                    {**reviewed, "expected_revision": "stale"}):
        response = await post(console, "admin/credential.delete", invalid)
        assert (await response.json())["error"]["code"] in {"confirmation_required", "config_conflict"}
        assert {item["reference"] for item in vault.list()} == {old, new}
    response = await post(console, "admin/credential.delete", reviewed)
    assert (await response.json())["result"]["removed"]
    assert [item["reference"] for item in vault.list()] == [new]


async def test_real_configuration_transactions_refs_conflicts_and_export(real_console):
    client, manager, target = real_console
    console = (client, manager)
    original = await state(real_console)
    credentials = await post(console, "admin/credential.set", {"name": "lab-password", "value": "PRIVATE_TEST_VALUE"})
    assert credentials.status == 200, await credentials.text()
    reference = (await credentials.json())["result"]["reference"]
    config = {**target, "password_ref": reference}
    body = {"name": "lab", "config": config, "expected_revision": original["revision"], "dry_run": True}
    preview = await post(console, "admin/target.create", body)
    assert preview.status == 200, await preview.text()
    assert (await preview.json())["result"]["diff"]
    assert manager.config.read()["targets"] == {}
    assert (await post(console, "admin/target.create", {**body, "dry_run": False})).status == 200
    assert manager.config.target("lab")["password_ref"] == reference
    current = await state(real_console)
    assert current["targets"][0]["config"]["password_ref"] == reference
    assert current["revision"] != original["revision"]
    conflict = await post(console, "admin/target.patch", {"name": "lab", "patch": {"encoding": "ascii"},
        "expected_revision": original["revision"], "dry_run": False})
    assert (await conflict.json())["error"]["code"] == "config_conflict"
    exported = await post(console, "admin/config.export")
    export = (await exported.json())["result"]
    assert export["includes_credentials"] is False
    assert export["config"]["targets"]["lab"]["password_ref"] == reference
    assert "PRIVATE_TEST_VALUE" not in str(current)
    assert "PRIVATE_TEST_VALUE" not in await exported.text()
    assert "PRIVATE_TEST_VALUE" not in manager.config.path.read_text(encoding="utf-8")
    assert "PRIVATE_TEST_VALUE" not in str(manager.store.list("console_audit"))


async def test_real_inline_device_password_is_previewed_without_storing_or_exposing_it(real_console):
    client, manager, target = real_console
    console = (client, manager)
    original = await state(real_console)
    password = "INLINE_DEVICE_HTTP_SECRET"
    body = {"name": "inline", "mode": "create", "config": target, "password": password,
            "expected_revision": original["revision"], "dry_run": True}
    preview = await post(console, "admin/target.save", body)
    assert preview.status == 200, await preview.text()
    assert password not in await preview.text()
    assert manager.console.administration.vault.list() == []
    assert manager.config.read()["targets"] == {}
    saved = await post(console, "admin/target.save", {**body, "dry_run": False})
    assert saved.status == 200, await saved.text()
    assert password not in await saved.text()
    result = (await saved.json())["result"]
    assert result["password_updated"]
    assert result["config"]["password_ref"].startswith("memory:")
    current = await state(real_console)
    assert current["targets"][0]["authentication"]["state"] == "ready"
    assert password not in json.dumps(current)
    assert password not in manager.config.path.read_text(encoding="utf-8")
    assert password not in json.dumps(manager.store.list("console_audit"))
    exported = await post(console, "admin/config.export")
    assert password not in await exported.text()
    # Same-origin authentication still covers the new form action.
    denied = await client.post("/ui/api/admin/target.save", headers=headers(client, origin=False), json=body)
    assert denied.status == 403


async def test_real_ssh_console_input_takeover_expiry_and_explicit_handback(real_console):
    client, manager, target = real_console
    manager.config.put("lab", target)
    console = (client, manager)
    open_receipt = "/ui/api/sessions/open/requests/open-1"
    assert (await client.get(open_receipt, headers=headers(client))).status == 404
    assert not manager.sessions and not manager.store.list("console_open_request")
    opened_response = await post(console, "sessions/open", reviewed_open(manager, "open-1"))
    assert opened_response.status == 200, await opened_response.text()
    opened = (await opened_response.json())["result"]
    id = opened["id"]
    assert "control_token" not in opened
    assert opened["controller"] == "developer:" + TAB
    assert (await client.get(open_receipt, headers=headers(client, tab=OTHER_TAB))).status == 404
    locator = "console-open-" + hashlib.sha256(f"{TAB}\0open-1".encode()).hexdigest()[:40]
    observed = await client.get("/ui/api/sessions/open/receipts/" + locator, headers=headers(client, tab=OTHER_TAB))
    assert observed.status == 200
    observed_result = (await observed.json())["result"]
    assert observed_result["id"] == id and observed_result["open_request_id"] == locator
    assert "controller" not in observed_result and "control_token" not in observed_result
    assert manager.session_get(id)["controller"] == "developer:" + TAB
    fake = "/ui/api/sessions/open/receipts/console-open-" + "0" * 40
    manager.store.put({"id": fake.split("/")[-1], "kind": "exec", "session_id": id})
    assert (await client.get(fake, headers=headers(client))).status == 404
    for _ in range(2):
        receipt = await client.get(open_receipt, headers=headers(client))
        assert (await receipt.json())["result"]["id"] == id
    assert list(manager.sessions) == [id]
    input_receipt = f"/ui/api/sessions/{id}/steps/input-1"
    assert (await client.get(input_receipt, headers=headers(client))).status == 404
    assert not manager.store.list("session_step")
    with pytest.raises(RemoteError, match="explicitly hand") as blocked:
        await manager.session_claim(id, force=True)
    assert blocked.value.code == "developer_control"
    sent = {"data": "only-once-echo", "request_id": "input-1", "pattern": "only-once-echo", "timeout": 2}
    first = await post(console, f"sessions/{id}/write", sent)
    assert first.status == 200, await first.text()
    assert (await first.json())["result"]["observation"]["matched"] is True
    for _ in range(2):
        receipt = await client.get(input_receipt, headers=headers(client))
        assert (await receipt.json())["result"]["written"] is True
        assert "control_token" not in await receipt.text()
    assert (await post(console, f"sessions/{id}/write", sent)).status == 200
    output = manager.session_read(id)["data"]
    # PTY echo and this test server's echo can both appear, while the durable
    # input generation proves that a retry did not send another command.
    assert 1 <= output.count("only-once-echo") <= 2
    assert manager.session_get(id)["input_generation"] == 1
    assert len(manager.store.list("session_step")) == 1
    assert manager.session_get(id)["source"] == "developer_console"
    assert (await post(console, f"sessions/{id}/write", {**sent, "request_id": "input-2"}, tab=OTHER_TAB)).status == 400
    takeover = await post(console, f"sessions/{id}/claim", {"force": True}, tab=OTHER_TAB)
    assert takeover.status == 200, await takeover.text()
    assert (await post(console, f"sessions/{id}/heartbeat")).status == 400
    manager.sessions[id].control_expires_at = time.time() - 1
    expired = await post(console, f"sessions/{id}/write", {**sent, "request_id": "input-3"}, tab=OTHER_TAB)
    assert (await expired.json())["error"]["code"] in {"control_expired", "control_required"}
    assert manager.session_get(id)["control_state"] == "developer_hold"
    with pytest.raises(RemoteError) as blocked:
        await manager.session_claim(id, force=True)
    assert blocked.value.code == "developer_control"
    assert (await post(console, f"sessions/{id}/claim", {"force": True}, tab=OTHER_TAB)).status == 200
    assert (await post(console, f"sessions/{id}/release", {"abandon": True}, tab=OTHER_TAB)).status == 200
    with pytest.raises(RemoteError):
        await manager.session_claim(id, force=True)
    assert (await post(console, f"sessions/{id}/claim", {"force": True}, tab=OTHER_TAB)).status == 200
    assert (await post(console, f"sessions/{id}/release", {}, tab=OTHER_TAB)).status == 200
    agent = await manager.session_claim(id)
    assert agent["controller"] == "agent"
    await manager.session_close(id, agent["control_token"])
    audit = manager.store.list("console_audit")
    assert any(item["action"] == "session.write" for item in audit)
    assert all("control_token" not in str(item) for item in audit)


async def test_real_manager_sensitive_echo_and_helper_only_on_explicit_action(real_console, monkeypatch):
    from remote_mng.jobs import JobClient
    client, manager, target = real_console
    manager.config.put("lab", target)
    console = (client, manager)
    calls = []

    async def install(self):
        calls.append(("install", self.helper_dir))
        return {"installed": True, "helper_dir": self.helper_dir}

    async def cleanup(self, job_ids, apply=False, expected_plan=None):
        calls.append(("cleanup", job_ids, apply, expected_plan))
        return {"plan_id": "exact-reviewed-plan", "applied": apply, "scope": "logs_only"}

    monkeypatch.setattr(JobClient, "install", install)
    monkeypatch.setattr(JobClient, "cleanup", cleanup)
    assert (await client.get("/ui/api/overview", headers=headers(client))).status == 200
    await state(real_console)
    assert calls == []
    installed = await post(console, "targets/lab/helper/install")
    assert installed.status == 200, await installed.text()
    assert calls[0][0] == "install"
    preview = await post(console, "targets/lab/helper/cleanup", {"job_ids": ["job-1"]})
    assert preview.status == 200
    assert calls[-1] == ("cleanup", ["job-1"], False, None)
    applied = await post(console, "targets/lab/helper/cleanup", {"job_ids": ["job-1"], "apply": True,
                                                               "expected_plan": "exact-reviewed-plan"})
    assert applied.status == 200
    assert calls[-1] == ("cleanup", ["job-1"], True, "exact-reviewed-plan")
    opened = await post(console, "sessions/open", reviewed_open(manager, "open-1"))
    id = (await opened.json())["result"]["id"]
    secret = "SENSITIVE_TERMINAL_ENTRY"
    sent = await post(console, f"sessions/{id}/write", {"data": secret, "request_id": "sensitive-1",
                        "sensitive": True, "pattern": "[REDACTED]", "timeout": 2})
    assert sent.status == 200, await sent.text()
    assert secret not in await sent.text()
    logs = await client.get(f"/ui/api/logs?kind=session&id={id}", headers=headers(client))
    assert secret not in await logs.text()
    assert "[REDACTED]" in await logs.text()
    assert secret not in str(manager.store.list("console_audit"))


async def test_real_force_takeover_stops_observation_without_replaying_input(real_console):
    client, manager, target = real_console
    manager.config.put("lab", target)
    console = (client, manager)
    opened = await post(console, "sessions/open", reviewed_open(manager, "open-1"))
    id = (await opened.json())["result"]["id"]
    waiting = asyncio.create_task(post(console, f"sessions/{id}/write", {
        "data": "start-one-work", "request_id": "long-observation", "pattern": "will-not-appear", "timeout": 20}))
    for _ in range(100):
        if manager.store.list("session_step"):
            break
        await asyncio.sleep(0.01)
    takeover = await asyncio.wait_for(post(console, f"sessions/{id}/claim", {"force": True}, tab=OTHER_TAB), 2)
    assert takeover.status == 200, await takeover.text()
    original = await asyncio.wait_for(waiting, 2)
    assert original.status == 200, await original.text()
    value = (await original.json())["result"]
    assert value["outcome"] == "unknown"
    assert value["reason"] == "local_observation_stopped"
    assert manager.session_get(id)["input_generation"] == 1
    assert manager.session_get(id)["controller"] == "developer:" + OTHER_TAB


async def test_real_profile_test_retries_do_not_reenter_or_reclaim(real_console):
    client, manager, target = real_console
    manager.config.put("lab", target)
    revision = manager.config._revision(manager.config.read())
    await manager.console.call("profile.create", {"name": "test-frontend", "config": {
        "name": "test-frontend", "enter": "enter-frontend-once", "prompt": "enter-frontend-once", "timeout": 2},
        "expected_revision": revision, "dry_run": False})
    console = (client, manager)
    body = reviewed_open(manager, "profile-opening-1")
    first = await post(console, "profiles/test-frontend/test", body)
    assert first.status == 200, await first.text()
    id = (await first.json())["result"]["id"]
    assert manager.session_get(id)["input_generation"] == 1
    assert (await post(console, f"sessions/{id}/claim", {"force": True}, tab=OTHER_TAB)).status == 200
    repeated = await post(console, "profiles/test-frontend/test", body)
    assert repeated.status == 200, await repeated.text()
    assert (await repeated.json())["result"]["id"] == id
    assert (await repeated.json())["result"]["controller"] == "developer:" + OTHER_TAB
    assert manager.session_get(id)["input_generation"] == 1
    assert len(manager.store.list("session")) == 1
    assert len(manager.store.list("console_open_request")) == 1


async def test_real_manager_restart_preserves_unknown_open_request(tmp_path):
    from remote_mng.core import Manager as RealManager
    home = tmp_path / "restart-manager"
    original = RealManager(home)
    request_id = "restarted-opening"
    identifier = "console-open-" + hashlib.sha256(f"{TAB}\0{request_id}".encode()).hexdigest()[:40]
    fingerprint = hashlib.sha256(json.dumps({"target": "lab"}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    original.store.put({"id": identifier, "kind": "console_open_request", "state": "pending",
                        "request_fingerprint": fingerprint, "request_id": request_id, "target": "lab"})
    await original.close()
    restarted = RealManager(home)
    app = web.Application()
    install_dashboard(app, restarted, TOKEN, lambda: {})
    try:
        async with TestClient(TestServer(app, host="127.0.0.1")) as client:
            response = await client.get("/ui/api/sessions/open/requests/" + request_id, headers=headers(client))
            assert response.status == 200, await response.text()
            result = (await response.json())["result"]
            assert result["outcome"] == "unknown"
            assert restarted.sessions == {}
            assert restarted.store.get(identifier)["state"] == "unknown"
    finally:
        await restarted.close()


async def test_real_connection_passwords_cross_http_as_input_only_and_authenticate_transfer(real_console):
    client, manager, target = real_console
    console = (client, manager)
    original = await state(real_console)
    secret = "HTTP_ONLY_TRANSFER_SECRET"
    body = {"name": "nested", "mode": "create", "config": {
        **target, "jump": {"host": "jump.invalid"}, "transfer": {**target}},
        "connection_passwords": {"jump": "HTTP_ONLY_JUMP_SECRET", "transfer": secret},
        "expected_revision": original["revision"], "dry_run": True}
    preview = await post(console, "admin/target.save", body)
    assert preview.status == 200, await preview.text()
    assert manager.console.administration.vault.list() == []
    saved = await post(console, "admin/target.save", {**body, "dry_run": False})
    assert saved.status == 200, await saved.text()
    result = (await saved.json())["result"]
    assert result["password_updated"]
    from remote_mng.credentials import resolve as resolve_credential
    from remote_mng.transports import _transfer_target
    assert resolve_credential(_transfer_target(manager.config.target("nested")), "password_env") == secret
    for value in body["connection_passwords"].values():
        assert value not in await preview.text()
        assert value not in await saved.text()
        assert value not in json.dumps(await state(real_console))
        assert value not in manager.config.path.read_text(encoding="utf-8")
        assert value not in json.dumps(manager.store.list("console_audit"))
    denied = await client.post("/ui/api/admin/target.save", headers=headers(client, origin=False), json=body)
    assert denied.status == 403


def test_admin_public_removes_whole_connection_password_map():
    from remote_mng.console_api import _admin_public
    assert _admin_public({"connection_passwords": {"jump": "private"}, "config": {"password_ref": "editable"}}) == {"config": {"password_ref": "editable"}}


async def test_incomplete_device_card_cannot_change_an_identical_replacement_or_store_a_password(real_console):
    client, manager, target = real_console
    manager.config.put("lab", target)
    original = await state(real_console)
    item = original["targets"][0]
    dto = {"name": "lab", "mode": "replace", "config": {**item["config"], "encoding": "ascii"},
           "expected_revision": original["revision"], "password": "synthetic-only", "dry_run": False}
    manager.config.remove("lab")
    manager.config.put("lab", target)
    fresh = await state(real_console)
    assert fresh["revision"] == original["revision"]
    assert fresh["targets"][0]["target_generation"] != item["target_generation"]
    for binding in ({}, {"expected_target_generation": item["target_generation"]},
                    {"expected_target_generation": item["target_generation"],
                     "expected_target_config_fingerprint": item["target_config_fingerprint"]}):
        rejected = await post((client, manager), "admin/target.save", {**dto, **binding})
        assert rejected.status == 400
        assert (await rejected.json())["error"]["code"] in {"invalid_params", "target_binding_changed"}
    assert (await state(real_console))["revision"] == original["revision"]
    assert not manager.console.administration.vault.list()


async def test_stale_card_cannot_connect_or_start_an_inspection_of_a_replaced_account(real_console, monkeypatch):
    client, manager, target = real_console
    manager.config.put("lab", target)
    expected = {"expected_" + k: v for k, v in manager.target_check_binding("lab").items()}
    manager.config.put("lab", {**target, "username": "replacement"})
    opener = AsyncMock(side_effect=AssertionError("An obsolete device card attempted a connection"))
    monkeypatch.setattr(manager, "open_check_connection", opener)
    for path, params in (("connection-test", expected), ("inspections", {"request_id": "reviewed", **expected})):
        reply = await post((client, manager), "targets/lab/" + path, params)
        assert reply.status == 400
        assert (await reply.json())["error"]["code"] == "target_binding_changed"
    opener.assert_not_awaited()


async def test_stale_monitor_controls_cannot_sample_or_reconfigure_another_account(real_console, monkeypatch):
    client, manager, target = real_console
    manager.config.put("lab", target)
    status = manager.monitoring.status("lab")
    binding = {"expected_generation": status["target_generation"],
               "expected_config_fingerprint": status["target_config_fingerprint"]}
    manager.config.put("lab", {**target, "username": "replacement"})
    probe = AsyncMock(side_effect=AssertionError("The replacement was sampled from an obsolete device card"))
    monkeypatch.setattr("remote_mng.transports.run_command", probe)
    for action, params in (("refresh", binding),
                           ("configure", {**binding, "expected_revision": status["revision"], "settings": {"interval": 77}})):
        reply = await post((client, manager), "targets/lab/monitor/" + action, params)
        assert reply.status == 400
        assert (await reply.json())["error"]["code"] in {"monitor_conflict", "target_binding_changed"}
    assert not manager.monitoring.status("lab")["summary"]["enrolled"]
    assert manager.monitoring.status("lab")["settings"]["interval"] != 77
    probe.assert_not_awaited()

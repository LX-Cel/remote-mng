"""Real manager/HTTP checks must not display stale helper success after failure."""

from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from remote_mng.core import Manager
from remote_mng.dashboard import install_dashboard
from remote_mng.diagnostics import inspect_target
from remote_mng.errors import RemoteError
from remote_mng.jobs import JobClient


TOKEN = "helper-cache-test-" + "x" * 40


@pytest.fixture
async def helper_console(tmp_path, monkeypatch):
    manager = Manager(tmp_path / "home")
    manager.config.put("lab", {"host": "fixture.invalid"})
    health = AsyncMock(return_value={"protocol": 1, "supported": True, "storage_protocol": 1,
                                    "free_bytes": 50_000_000, "used_bytes": 0, "space_ready": True})
    monkeypatch.setattr(JobClient, "health", health)
    app = web.Application()
    install_dashboard(app, manager, TOKEN, lambda: {})
    try:
        async with TestClient(TestServer(app, host="127.0.0.1")) as client:
            yield client, manager, health
    finally:
        await manager.close()


def headers(client):
    return {"Authorization": "Bearer " + TOKEN, "Origin": str(client.make_url("/")).rstrip("/")}


async def reviewed_target(client):
    response = await client.get("/ui/api/overview", headers=headers(client))
    assert response.status == 200, await response.text()
    return (await response.json())["result"]["targets"][0]


async def observations(client, target):
    return await client.get("/ui/api/targets/lab/observations", headers=headers(client),
                            params={"generation": target["target_generation"], "fingerprint": target["target_config_fingerprint"]})


async def storage(client):
    row = await reviewed_target(client)
    assert set(row["storage"] or {}) <= {"state", "checked_at"}
    response = await observations(client, row)
    assert response.status == 200, await response.text()
    return (await response.json())["result"]["storage"]


async def test_failed_storage_check_replaces_previous_success_in_local_details(helper_console):
    client, _, health = helper_console
    assert (await client.post("/ui/api/targets/lab/health", headers=headers(client), json={})).status == 200
    first = await storage(client)
    assert first["space_ready"] is True
    health.side_effect = RemoteError("helper_not_installed", "No readable helper")
    response = await client.post("/ui/api/targets/lab/health", headers=headers(client), json={})
    assert response.status == 400
    current = await storage(client)
    assert health.await_count == 2
    assert current.get("error", {}).get("code") == "helper_not_installed", current
    assert current["available"] is False
    assert current["checked_at"] >= first["checked_at"]
    assert "free_bytes" not in current


async def test_changed_helper_configuration_invalidates_cached_check(helper_console):
    client, manager, _ = helper_console
    await manager.job_health("lab")
    assert (await storage(client))["space_ready"] is True
    config = manager.config.read()["targets"]["lab"]
    config["helper_min_free_bytes"] += 1024
    manager.config.put("lab", config)
    assert await storage(client) is None


async def test_recreated_device_name_does_not_reuse_previous_helper_check(helper_console):
    client, manager, _ = helper_console
    await manager.job_health("lab")
    original = await storage(client)
    assert original is not None
    config = manager.config.read()["targets"]["lab"]
    manager.config.remove("lab")
    manager.config.put("lab", config)
    assert await storage(client) is None
    await manager.job_health("lab")
    assert (await storage(client))["target_generation"] != original["target_generation"]


async def test_legacy_unbound_success_requires_a_new_explicit_check(helper_console):
    client, manager, _ = helper_console
    manager.store.put({"id": "legacy-health", "kind": "storage_health", "target": "lab",
                       "checked_at": 123, "space_ready": True})
    assert await storage(client) is None


async def test_failed_storage_check_redacts_diagnostics_before_persisting(helper_console, monkeypatch):
    client, manager, health = helper_console
    monkeypatch.setenv("RMG_FIXTURE_PASSWORD", "private-cache-test-value")
    config = manager.config.read()["targets"]["lab"]
    config["password_env"] = "RMG_FIXTURE_PASSWORD"
    manager.config.put("lab", config)
    health.side_effect = RemoteError("connection_failed", "private-cache-test-value",
                                    {"stderr": "private-cache-test-value"})
    with pytest.raises(RemoteError):
        await manager.job_health("lab")
    current = await storage(client)
    assert current["error"]["message"] == "[REDACTED]"
    assert "private-cache-test-value" not in str(manager.store.list("storage_health"))


async def test_inflight_check_cannot_attach_to_changed_configuration(helper_console):
    client, manager, health = helper_console

    async def changed_during_check():
        config = manager.config.read()["targets"]["lab"]
        config["helper_min_free_bytes"] += 1024
        manager.config.put("lab", config)
        return {"space_ready": True}

    health.side_effect = changed_during_check
    await manager.job_health("lab")
    assert await storage(client) is None


async def test_inspection_is_bound_and_invalidated_with_helper_configuration(helper_console, monkeypatch):
    client, manager, _ = helper_console
    manager.config.put("lab", {"host": "fixture.invalid", "protocol": "telnet", "shell": "unknown"})
    terminal = AsyncMock(conn=None, diagnostic=None, login_tail="CTP> ")
    monkeypatch.setattr("remote_mng.transports.open_terminal", AsyncMock(return_value=terminal))
    report = await inspect_target(manager, "lab")
    target = await reviewed_target(client)
    assert target["details_available"] and "checks" not in target["inspection"]
    detail = (await (await observations(client, target)).json())["result"]
    assert detail["inspection"]["target_generation"] == target["target_generation"] == report["target_generation"]
    assert detail["inspection"]["checks"]
    config = manager.config.read()["targets"]["lab"]
    config["helper_dir"] = "/opt/new-helper"
    manager.config.put("lab", config)
    assert (await (await observations(client, target)).json())["error"]["code"] == "target_binding_changed"
    response = await client.get("/ui/api/overview", headers=headers(client))
    assert (await response.json())["result"]["targets"][0]["inspection"] is None


async def test_install_requires_the_configuration_the_developer_reviewed(helper_console, monkeypatch):
    client, manager, _ = helper_console
    install = AsyncMock(return_value={"installed": True, "verified": True, "protocol": 1})
    monkeypatch.setattr(JobClient, "install", install)
    revision = manager.config._revision(manager.config.read())
    config = manager.config.read()["targets"]["lab"]
    config["host"] = "replacement.invalid"
    manager.config.put("lab", config)
    response = await client.post("/ui/api/targets/lab/helper/install", headers=headers(client),
                                 json={"expected_revision": revision})
    assert response.status == 400
    assert (await response.json())["error"]["code"] == "config_conflict"
    install.assert_not_awaited()
    current_revision = manager.config._revision(manager.config.read())
    response = await client.post("/ui/api/targets/lab/helper/install", headers=headers(client),
                                 json={"expected_revision": current_revision})
    assert response.status == 200, await response.text()
    install.assert_awaited_once()


async def test_install_rejects_same_configuration_recreated_device(helper_console, monkeypatch):
    client, manager, _ = helper_console
    # Normalize defaults once so re-serializing the same configuration leaves
    # the revision unchanged (including integral/float default representation).
    manager.config.put("lab", manager.config.read()["targets"]["lab"])
    revision = manager.config._revision(manager.config.read())
    generation = manager.lifecycle.current("lab")
    config = manager.config.read()["targets"]["lab"]
    manager.config.remove("lab")
    manager.config.put("lab", config)
    assert manager.config._revision(manager.config.read()) == revision
    assert manager.lifecycle.current("lab") != generation
    install = AsyncMock(return_value={"installed": True, "verified": True, "protocol": 1})
    monkeypatch.setattr(JobClient, "install", install)
    response = await client.post("/ui/api/targets/lab/helper/install", headers=headers(client),
                                 json={"expected_revision": revision, "expected_target_generation": generation})
    assert response.status == 400
    assert (await response.json())["error"]["code"] == "target_binding_changed"
    install.assert_not_awaited()
    response = await client.post("/ui/api/targets/lab/helper/install", headers=headers(client),
                                 json={"expected_revision": revision,
                                       "expected_target_generation": manager.lifecycle.current("lab")})
    assert response.status == 200, await response.text()
    install.assert_awaited_once()


async def test_administration_and_overview_share_device_check_binding(helper_console):
    client, manager, _ = helper_console
    response = await client.get("/ui/api/admin", headers=headers(client))
    assert response.status == 200, await response.text()
    target = (await response.json())["result"]["targets"][0]
    expected = manager.target_check_binding("lab")
    for key, value in expected.items():
        assert target.get(key) == value
        assert key not in target["config"]

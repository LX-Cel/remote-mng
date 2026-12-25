"""Route evidence, bounded scheduling and transactional collection on synthetic targets."""
# ruff: noqa: F811 -- shared pytest fixtures are injected by name.
import asyncio
import base64
import json
import sqlite3
import statistics
import threading
import time
from unittest.mock import Mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from remote_mng import credential_storage
from remote_mng.core import Manager
from remote_mng.dashboard import install_dashboard
from remote_mng.errors import RemoteError
from test_monitoring import monitor  # noqa: F401


async def test_independent_file_success_retains_terminal_failure_and_repair(monitor):
    service, manager, state, _ = monitor
    binding = manager.target_check_binding("lab")
    await service.refresh("lab")
    state["error"] = "connection_refused"
    await service.refresh("lab")
    service.connected("lab", binding, "file")
    result = service.status("lab")["summary"]
    assert result == service.overview_rows()[0]["monitor"]["summary"]
    assert (result["state"], result["primary_action"]) == ("file_only", "file")
    assert result["channels"]["terminal"]["error"]["code"] == "connection_refused"
    assert result["channels"]["file"]["state"] == "online"
    with service.db:
        service.db.execute("UPDATE monitor_connections SET confirmed=0 WHERE channel='file'")
    assert service.status("lab")["summary"]["channels"]["file"]["state"] == "stale"
    service.connected("lab", binding, "terminal")
    fixed = service.status("lab")["summary"]
    assert fixed["primary_action"] == "terminal" and fixed["channels"]["terminal"]["error"] is None


@pytest.mark.parametrize("boundary", ["_event", "_logs", "_save", "_prune_events"])
async def test_interrupted_sample_has_no_visible_partial_event_or_cursor(monitor, monkeypatch, boundary):
    svc, _, raw, _ = monitor
    svc.configure("lab", {"log_paths": ["/fixture.log"]})
    raw.update(log_status_0="ok", log_meta_0="1:2|0|3|1", log_data_0=base64.b64encode(b"one").decode())
    await svc.refresh("lab")
    binding, before = svc._load("lab")
    old_events = svc.events("lab")["events"]
    old_routes = svc.evidence.routes(binding["target_generation"])
    fragments = dict(svc.fragments)
    raw.update(boot_id="second", log_meta_0="1:2|3|8|0", log_data_0=base64.b64encode(b" two\n").decode())
    database = svc.db.execute("PRAGMA database_list").fetchone()[2]
    original = getattr(svc, boundary)

    def interrupt(*args, **kwargs):
        original(*args, **kwargs)
        with sqlite3.connect(database) as independent:
            assert independent.execute("SELECT count(*) FROM device_events").fetchone()[0] == len(old_events)
        raise OSError("simulated interrupted write")

    with monkeypatch.context() as patch:
        patch.setattr(svc, boundary, interrupt)
        with pytest.raises(OSError):
            await svc.refresh("lab")
    assert svc.events("lab")["events"] == old_events and svc._load("lab")[1] == before
    assert svc.fragments == fragments and svc.evidence.routes(binding["target_generation"]) == old_routes
    await svc.refresh("lab")
    events = svc.events("lab")["events"]
    assert sum(item.get("change") == "boot_id" for item in events) == 1
    assert sum(item["title"] == "one two" for item in events) == 1


async def test_test_claim_defers_sampling_for_agent_and_console_then_resumes(monitor):
    svc, _, _, calls = monitor
    first = await svc.refresh("lab")
    with svc.db:
        svc.db.execute("INSERT INTO testing_claims VALUES ('target:lab','run-fixture')")
    deferred = await svc.refresh("lab")
    assert len(calls) == 1 and first["snapshot"] == deferred["snapshot"]
    summary = deferred["summary"]
    assert summary["collection_deferred"] == {"reason": "test_resource_busy", "runs": ["run-fixture"]}
    assert svc.overview_rows()[0]["monitor"]["summary"] == summary
    with svc.db:
        svc.db.execute("DELETE FROM testing_claims WHERE run_id='run-fixture'")
    assert svc.overview_rows()[0]["monitor"]["summary"]["collection_deferred"] is None
    assert (await svc.refresh("lab"))["summary"]["state"] == "online" and len(calls) == 2


async def test_alias_of_a_managed_endpoint_shows_shared_resource_owner(monitor, monkeypatch):
    svc, mgr, _, _ = monitor
    mgr.config.put("alias", {"host": "127.0.0.1"})
    doc = mgr.config.read()
    doc["testing"] = {"devices": {"lab": {"resources": ["fixture-board"]}}}
    monkeypatch.setattr(mgr.config, "read", lambda: doc)
    with svc.db:
        svc.db.execute("INSERT INTO testing_claims VALUES ('resource:fixture-board','second-host-run')")
    row = next(item for item in svc.overview_rows() if item["name"] == "alias")
    assert row["monitor"]["summary"] == svc.status("alias")["summary"]
    assert row["monitor"]["summary"]["collection_deferred"]["runs"] == ["second-host-run"]


async def test_unlock_wakes_only_the_rejected_route_that_uses_this_vault(monitor):
    svc, mgr, state, calls = monitor
    admin = mgr.console.administration
    await admin.call("vault.setup", {"passphrase": "synthetic test passphrase"})
    ref = admin.vault.set("fixture", "synthetic password", storage="persistent")["reference"]
    mgr.config.put("saved", {"host": "fixture.invalid", "shell": "posix", "password_ref": ref})
    for target in ("saved", "lab"):
        svc.connected(target, mgr.target_check_binding(target))
    await admin.call("vault.lock", {})
    state["error"] = "authentication_failed"
    for target in ("saved", "lab"):
        assert (await svc.refresh(target))["summary"]["state"] == "auth_required"
    svc.next_due.clear()
    svc.start()
    await asyncio.sleep(.05)
    assert len(calls) == 2
    await admin.call("vault.unlock", {"passphrase": "synthetic test passphrase"})
    gen = mgr.lifecycle.current("saved")
    with svc.db:
        svc.db.execute("INSERT INTO testing_claims VALUES ('target:saved','occupied')")
    await svc._begin("saved", mgr.target_check_binding("saved"), scheduled=True)
    assert (gen, "terminal") in svc.retry_channels and len(calls) == 2
    with svc.db:
        svc.db.execute("DELETE FROM testing_claims WHERE run_id='occupied'")
    svc.next_due[gen] = 0
    state.pop("error")
    for _ in range(50):
        await asyncio.sleep(.04)
        if len(calls) > 2:
            break
    assert len(calls) == 3 and svc.status("saved")["summary"]["state"] == "online"
    assert svc.status("lab")["summary"]["state"] == "auth_required"


async def test_slow_first_save_allows_queries_and_rechecks_revision(monitor, monkeypatch):
    svc, mgr, _, _ = monitor
    admin = mgr.console.administration
    admin.vault._backend = {"kind": "dpapi", "automatic_unlock": True}
    entered, release = threading.Event(), threading.Event()

    def protect(*args):
        entered.set()
        assert release.wait(4), "event loop stopped before releasing the backend"
        return {"kind": "dpapi", "wrapped_key": "Zml4dHVyZQ=="}

    monkeypatch.setattr(credential_storage, "protect_key", protect)
    pending = asyncio.create_task(admin.call("target.save", {"name": "saved", "mode": "create",
        "config": {"host": "fixture.invalid"}, "password": "synthetic fixture", "remember_password": True,
        "dry_run": False, "expected_revision": mgr.config._revision(mgr.config.read())}))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        assert svc.status("lab")["summary"]["state"] == "never_connected"
        assert mgr.session_list() == [] and not pending.done()
        mgr.config.put("other", {"host": "reserved.invalid"})
    finally:
        release.set()
    with pytest.raises(RemoteError) as error:
        await pending
    assert error.value.code == "config_conflict"
    assert not admin.vault.status()["configured"] and "saved" not in mgr.config.read()["targets"]


async def test_queue_is_bounded_and_records_sanitized_collector_failures(monitor, monkeypatch):
    svc, mgr, raw, calls = monitor
    targets = ["lab", "two", "three", "healthy"]
    gates = asyncio.Event()
    raw["wait"] = gates
    for name in targets:
        if name != "lab":
            mgr.config.put(name, {"host": name + ".invalid", "shell": "posix"})
        svc.connected(name, mgr.target_check_binding(name))
    original = svc._save

    def save(target, *args, **kwargs):
        if target == "two":
            raise ValueError("do not publish private fixture")
        return original(target, *args, **kwargs)

    monkeypatch.setattr(svc, "_save", save)
    svc.next_due.clear()
    svc.start()
    try:
        for _ in range(25):
            await asyncio.sleep(.02)
            if len(calls) == 2:
                break
        states = [svc.status(name)["schedule"] for name in targets]
        assert len(svc.tasks) == 2 and sum(s["state"] == "queued" for s in states) == 2
        assert sum(s["state"] == "running" for s in states) == 2
        assert all(s["last_scheduled_at"] and s["wait_seconds"] >= 0 for s in states)
    finally:
        gates.set()
    for _ in range(80):
        await asyncio.sleep(.03)
        if len(calls) >= 4 and not svc.tasks:
            break
    assert len(calls) == 4 and svc.status("healthy")["summary"]["system_logins"] == 2
    for name in ("lab", "three", "healthy"):
        assert svc.status(name)["schedule"]["last_error"] is None
        assert svc.status(name)["summary"]["system_logins"] == 2
    error = svc.status("two")["schedule"]["last_error"]
    assert error["code"] == "monitor_failed" and "private" not in json.dumps(error)


@pytest.mark.parametrize("size", [1, 10, 100])
async def test_overview_single_snapshot_and_bounded_queries(tmp_path, monkeypatch, size):
    mgr = Manager(tmp_path)
    try:
        for i in range(size):
            mgr.config.put(f"device-{i}", {"host": f"device-{i}.invalid"})
        # Older actionable work is independent from the recent 100.
        mgr.taskbook.create("still-running", "First task", "device-0")
        with mgr.store.db as db:
            for i in range(101):
                task = {"id": f"done-{i}", "title": "Archived", "target": f"device-{i % size}", "sealed": True}
                db.execute("INSERT INTO taskbook_tasks VALUES (?,?)", (task["id"], json.dumps(task)))
                db.execute("INSERT INTO taskbook_steps VALUES (?, 'done', ?)", (task["id"], '{"id":"done","state":"succeeded"}'))
        read = Mock(wraps=mgr.config.read)
        monkeypatch.setattr(mgr.config, "read", read)
        app = web.Application()
        token = "overview-fixture-" + "x" * 32
        install_dashboard(app, mgr, token, lambda: {})
        durations, statements = [], []
        async with TestClient(TestServer(app, host="127.0.0.1")) as client:
            headers = {"Authorization": "Bearer " + token}
            for _ in range(4):
                statements.clear()
                mgr.store.db.set_trace_callback(statements.append)
                read.reset_mock()
                start = time.perf_counter()
                response = await client.get("/ui/api/overview", headers=headers)
                data = (await response.json())["result"]
                length = len(await response.read())
                durations.append((time.perf_counter() - start) * 1000)
                assert read.call_count == 1 and len(statements) <= 23
                assert len(data["targets"]) == size and not any(row["details_available"] for row in data["targets"])
                assert data["counts"]["active_tasks"] == 1 and data["active_tasks"][0]["id"] == "still-running"
                assert all(t["id"] != "still-running" for t in data["tasks"])
            print(f"overview: devices={size}, reads={read.call_count}, SQL={len(statements)}, bytes={length}, median_ms={statistics.median(durations[1:]):.2f}")
            mgr.store.db.set_trace_callback(None)
            old = data["targets"][0]
            mgr.taskbook.seal("still-running")
            mgr.config.put(old["name"], {"host": "replacement.invalid"})
            stale = await client.get(f"/ui/api/targets/{old['name']}/observations?generation={old['target_generation']}&fingerprint={old['target_config_fingerprint']}", headers=headers)
            assert (await stale.json())["error"]["code"] == "target_binding_changed"
    finally:
        mgr.store.db.set_trace_callback(None)
        await mgr.close()

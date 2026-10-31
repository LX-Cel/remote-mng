"""Device monitoring boundaries and observations, independent of a real device."""
import asyncio
import base64
import json
import re

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from remote_mng.core import Manager
from remote_mng import transports
from remote_mng.dashboard import install_dashboard
from remote_mng.errors import RemoteError
from remote_mng.monitoring import build_probe, parse_probe, parse_sessions, validate_settings


def framed(values):
    return "\n".join("RMG_MON_1\t" + key + "\t" + base64.b64encode(str(value).encode()).decode() for key, value in values.items())


@pytest.fixture
async def monitor(tmp_path, monkeypatch):
    manager = Manager(tmp_path)
    manager.config.put("lab", {"host": "127.0.0.1", "shell": "posix", "username": "root"})
    state = {"boot_id": "first-boot", "uptime": "123.45 0.00", "load": "0.1 0.0 0.0", "hostname": "fixture",
             "memory": "MemTotal: 1000 kB\nMemAvailable: 400 kB\n", "cpu": "cpu 10 0 20 100 0 0 0 0\n",
             "sessions_source": "who", "sessions": "root pts/1 2026-10-31 10:00 (192.0.2.1)\nroot pts/2 2026-10-31 10:01 (192.0.2.2)",
             "collector_tty": "/dev/pts/9", "file_0": "100 10", "file_1": "200 20", "file_2": "unavailable"}
    calls = []

    async def run(cfg, command, timeout=30):
        calls.append(command)
        if state.get("error"):
            raise RemoteError(state["error"], "Fixture connection failed")
        if state.get("wait"):
            await state["wait"].wait()
        nonce = re.search(r"RMG_MON_NONCE=([a-f0-9]+)", command)[1]
        return {"exit_code": 0, "stdout": framed({**state, "nonce": nonce, "done": nonce})}
    monkeypatch.setattr("remote_mng.transports.run_command", run)
    yield manager.monitoring, manager, state, calls
    await manager.close()


async def test_local_status_never_connects_and_shared_root_keeps_two_sessions(monitor):
    service, _, state, calls = monitor
    assert service.status("lab")["stale"] and calls == []
    result = await service.refresh("lab")
    assert result["snapshot"]["state"] == "online"
    assert result["snapshot"]["sessions"]["count"] == 2
    assert {row["source"] for row in result["snapshot"]["sessions"]["rows"]} == {"192.0.2.1", "192.0.2.2"}
    assert result["snapshot"]["sessions"]["coverage"] == "partial"
    state["sessions"] = ""
    assert (await service.refresh("lab"))["snapshot"]["sessions"]["count"] == 0
    state["sessions_source"] = "unavailable"
    assert (await service.refresh("lab"))["snapshot"]["sessions"]["count"] is None


async def test_changes_survive_disconnect_and_no_causal_attribution(monitor):
    service, _, state, _ = monitor
    await service.refresh("lab")
    state["error"] = "connection_refused"
    failed = await service.refresh("lab")
    assert failed["stale"] and failed["snapshot"]["state"] == "unreachable"
    state.pop("error")
    state.update(boot_id="next-boot", file_0="101 10", sessions="root pts/3 2026-10-31 11:00 (192.0.2.3)")
    await service.refresh("lab")
    events = service.events("lab")["events"]
    assert any(e.get("change") == "boot_id" for e in events)
    assert any(e.get("after") == "cksum:101:10" for e in events)
    assert all(e.get("attribution") == "unknown" for e in events if e["kind"] == "environment")
    assert sum(e["kind"] == "session" for e in events) == 3


async def test_log_offsets_deduplicate_rotation_and_redact(monitor):
    service, _, state, calls = monitor
    service.configure("lab", {"log_paths": ["/tmp/test.log"]})
    payload = "first line\npassword=hunter2\n".encode()
    state.update(log_status_0="ok", log_meta_0=f"1:2|0|{len(payload)}|1", log_data_0=base64.b64encode(payload).decode())
    await service.refresh("lab")
    state.update(log_meta_0=f"1:2|{len(payload)}|{len(payload)}|0", log_data_0="")
    await service.refresh("lab")
    events = service.events("lab")["events"]
    assert sum(e["kind"] == "log" for e in events) == 2
    assert "hunter2" not in json.dumps(events)
    assert f"'1:2' {len(payload)}" in calls[-1] or f"1:2 {len(payload)}" in calls[-1]
    state.update(log_meta_0="1:3|0|4|1", log_data_0=base64.b64encode(b"new\n").decode())
    await service.refresh("lab")
    assert any(e["title"] == "new" for e in service.events("lab")["events"])


async def test_configuration_race_discards_sample(monitor):
    service, manager, state, _ = monitor
    state["wait"] = asyncio.Event()
    pending = asyncio.create_task(service.refresh("lab"))
    await asyncio.sleep(0.02)
    service.configure("lab", {"interval": 30})
    state["wait"].set()
    await pending
    assert service.status("lab")["snapshot"] == {}
    assert not any(e["kind"] == "connection" for e in service.events("lab")["events"])


async def test_cannot_inject_commands_or_probe_restricted_frontend(monitor):
    service, manager, _, calls = monitor
    manager.config.put("menu", {"host": "127.0.0.1", "shell": "unknown"})
    result = await service.refresh("menu")
    assert result["snapshot"]["error"]["code"] == "monitor_shell_required" and not calls
    settings = validate_settings({"watch_paths": ["/tmp/a'; touch /tmp/b; '"], "log_paths": []})
    script = build_probe(settings, {}, "nonce")
    assert "'\"'\"'" in script
    with pytest.raises(RemoteError):
        service.configure("lab", {"watch_paths": ["/tmp/x\nrm -rf /"]})


@pytest.mark.parametrize("error,expected_state", [
    (None, "online"),
    ("shell_not_confirmed", "unverified"),
    ("login_required", "auth_required"),
    ("login_failed", "auth_required"),
])
async def test_auto_telnet_monitor_verifies_transport_and_preserves_failure_state(monitor, monkeypatch, error, expected_state):
    service, manager, state, calls = monitor
    manager.config.put("telnet-auto", {"protocol": "telnet", "host": "127.0.0.1"})
    original = transports.run_command
    configs = []

    async def capture(cfg, command, timeout=30):
        configs.append(cfg)
        return await original(cfg, command, timeout=timeout)

    monkeypatch.setattr(transports, "run_command", capture)
    if error:
        state["error"] = error
    result = await service.refresh("telnet-auto")
    assert len(calls) == 1 and len(configs) == 1
    assert configs[0]["shell"] == "auto"
    assert result["snapshot"]["state"] == expected_state
    if error:
        assert result["snapshot"]["error"]["code"] == error
        assert result["snapshot"]["state"] != "online"
        assert result["stale"] is True
    else:
        assert result["snapshot"]["metrics"]["boot_id"] == "first-boot"


async def test_settings_conflict_retention_and_reused_device_name(monitor):
    service, manager, _, _ = monitor
    current = service.status("lab")
    service.configure("lab", {"enabled": True}, expected_revision=current["revision"])
    with pytest.raises(RemoteError, match="变化"):
        service.configure("lab", {"interval": 10}, expected_revision=current["revision"])
    generation = current["target_generation"]
    for n in range(1005):
        service._event(generation, "fixture", str(n))
    assert manager.store.db.execute("SELECT COUNT(*) FROM device_events WHERE generation=?", (generation,)).fetchone()[0] == 1000
    manager.config.put("lab", {"host": "127.0.0.2", "shell": "posix"})
    assert not service.status("lab")["settings"]["enabled"]
    assert service.events("lab")["events"] == []


async def test_busy_testing_and_action_policy_block_remote_sampling(monitor):
    service, manager, _, calls = monitor
    manager.config.put("locked", {"host": "127.0.0.1", "allowed_actions": ["check"]})
    result = await service.refresh("locked")
    assert result["snapshot"]["error"]["code"] == "action_denied"
    assert calls == []


async def test_stale_data_and_scheduler_disable_and_restart(monitor):
    service, manager, _, calls = monitor
    service.configure("lab", {"enabled": True, "interval": 5})
    service.start()
    await asyncio.sleep(0.05)
    assert calls
    service.configure("lab", {"enabled": False})
    count = len(calls)
    await asyncio.sleep(1.1)
    assert len(calls) == count
    binding, record = service._load("lab")
    record["snapshot"]["observed_at"] = 1
    service._save("lab", binding, record)
    assert service.status("lab")["stale"]


async def test_console_readonly_auth_and_revision(monitor):
    service, manager, _, calls = monitor
    app = web.Application()
    token = "fixture-token-" + "x" * 40
    install_dashboard(app, manager, token, lambda: {"running": True})
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        asset = await client.get("/ui/monitor.js")
        assert asset.status == 200 and "window.rmgMonitor" in await asset.text()
        path = "/ui/api/targets/lab/monitor"
        assert (await client.get(path)).status == 401
        headers = {"Authorization": "Bearer " + token}
        response = await client.get(path, headers=headers)
        assert response.status == 200 and calls == []
        headers["Origin"] = str(client.make_url("/")).rstrip("/")
        response = await client.post(path + "/configure", headers=headers, json={"settings": {"enabled": True}})
        assert response.status == 400
        current = service.status("lab")
        response = await client.post(path + "/configure", headers=headers, json={"settings": {"enabled": True}, "expected_revision": current["revision"], "expected_generation": current["target_generation"]})
        assert response.status == 200 and calls == []
        assert (await client.post(path + "/refresh", headers=headers, json={})).status == 200
        assert calls


def test_protocol_rejects_duplicates_and_missing_completion():
    with pytest.raises(RemoteError):
        parse_probe(framed({"nonce": "x"}), "x")
    with pytest.raises(RemoteError):
        parse_probe(framed({"nonce": "x", "done": "x"}) + "\n" + framed({"nonce": "x"}), "x")
    rows = parse_sessions({"sessions_source": "who", "sessions": "root pts/0 Oct 31 10:00 (192.0.2.1)", "collector_tty": "/dev/pts/0"})
    assert rows["rows"][0]["monitor_connection"] is True


async def test_log_partial_secrets_never_persist_and_restart_skips_fragment(monitor):
    service, manager, state, _ = monitor
    service.configure("lab", {"log_paths": ["/tmp/test.log"]})
    payload = b"password=hunter"
    state.update(log_status_0="ok", log_meta_0=f"1:2|0|{len(payload)}|1", log_data_0=base64.b64encode(payload).decode())
    await service.refresh("lab")
    assert "hunter" not in str(manager.store.db.execute("SELECT data FROM device_monitor").fetchall())
    extra = b"2\nvalid line\n"
    state.update(log_meta_0=f"1:2|{len(payload)}|{len(payload) + len(extra)}|0", log_data_0=base64.b64encode(extra).decode())
    await service.refresh("lab")
    assert "hunter" not in json.dumps(service.events("lab"))
    assert any(e["title"] == "valid line" for e in service.events("lab")["events"])


async def test_restart_does_not_publish_a_secret_suffix_spanning_multiple_reads(monitor):
    service, _, state, _ = monitor
    service.configure("lab", {"log_paths": ["/tmp/test.log"]})
    offset = 0
    for chunk in (b"password=first", b"secret_middle", b"secret_end\nordinary\n"):
        state.update(log_status_0="ok", log_meta_0=f"1:2|{offset}|{offset + len(chunk)}|{int(offset == 0)}",
                     log_data_0=base64.b64encode(chunk).decode())
        await service.refresh("lab")
        offset += len(chunk)
        if chunk == b"password=first":
            service.fragments.clear()  # Manager restarted; raw incomplete line was not persisted.
    logs = [e["title"] for e in service.events("lab")["events"] if e["kind"] == "log"]
    assert logs == ["ordinary"]

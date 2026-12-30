"""Device monitoring boundaries and observations, independent of a real device."""
import asyncio
import base64
import json
import re
import time
from contextlib import asynccontextmanager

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
    service.configure("lab", {"watch_paths": ["/etc/hostname"]})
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


async def test_cannot_inject_commands_or_probe_restricted_frontend(monitor, monkeypatch):
    service, manager, _, calls = monitor
    manager.config.put("menu", {"host": "127.0.0.1", "shell": "unknown"})

    @asynccontextmanager
    async def authenticated(cfg):
        yield object()

    monkeypatch.setattr(transports, "ssh_connection", authenticated)
    result = await service.refresh("menu")
    assert result["summary"]["state"] == "online" and result["snapshot"]["metrics_unavailable"] and not calls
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
    manager.config.put("locked", {"host": "127.0.0.1", "allowed_actions": ["transfer"]})
    result = await service.refresh("locked")
    assert result["snapshot"]["error"]["code"] == "action_denied"
    assert calls == []


async def test_stale_data_and_stopping_extra_tracking_keeps_base_samples(monitor):
    service, manager, _, calls = monitor
    service.configure("lab", {"enabled": True, "interval": 5, "log_paths": ["/tmp/test.log"]})
    service.start()
    await asyncio.sleep(0.05)
    assert calls
    service.configure("lab", {"enabled": False})
    count = len(calls)
    await asyncio.sleep(1.1)
    assert len(calls) > count and "rmg_log 0 /tmp/test.log" not in calls[-1]
    binding, record = service._load("lab")
    record["snapshot"]["observed_at"] = 1
    service._save("lab", binding, record)
    assert service.status("lab")["stale"]


async def test_summary_tracks_confirmed_time_separate_counts_and_fresh_alerts(monitor):
    service, manager, state, calls = monitor
    binding = manager.target_check_binding("lab")
    service.connected("lab", binding, "terminal")
    first = service.status("lab")
    assert first["summary"]["state"] == "online" and first["summary"]["system_logins"] is None
    assert not first["settings"]["watch_paths"] and not first["settings"]["log_paths"] and not calls
    await service.refresh("lab")
    state.update(cpu="cpu 110 0 20 100 0 0 0 0", memory="MemTotal: 1000 kB\nMemAvailable: 100 kB")
    second = (await service.refresh("lab"))["summary"]
    assert second["local_sessions"] == 0 and second["system_logins"] == 2
    assert second["alerts"] == [{"metric": "cpu", "percent": 100}, {"metric": "memory", "percent": 90}]
    state["error"] = "connection_refused"
    lost = (await service.refresh("lab"))["summary"]
    assert lost["state"] == "unreachable" and lost["last_confirmed_at"] == second["last_confirmed_at"]
    assert lost["alerts"] == [] and lost["system_logins"] is None


@pytest.mark.parametrize("error,expected", [("authentication_failed", "auth_required"), ("host_key_untrusted", "trust_required")])
async def test_scheduler_holds_rejected_credentials_until_reconfirmed(monitor, error, expected):
    service, manager, state, calls = monitor
    binding = manager.target_check_binding("lab")
    service.connected("lab", binding)
    state["error"] = error
    report = (await service.refresh("lab"))["summary"]
    assert report["state"] == expected
    assert report["recovery"]["channel"] == "terminal"
    assert report["recovery"]["action"] == ("verify_identity" if expected == "trust_required" else "provide_credentials")
    service.next_due.clear()
    service.start()
    await asyncio.sleep(.05)
    assert len(calls) == 1
    state.pop("error")
    service.connected("lab", binding)
    recovered = service.status("lab")["summary"]
    assert recovered["state"] == "online" and "recovery" not in recovered
    service.next_due.clear()
    await asyncio.sleep(1.1)
    assert len(calls) == 2


async def test_file_only_samples_its_own_route_and_stale_success_cannot_enroll(monitor, monkeypatch):
    service, manager, _, calls = monitor
    manager.config.put("routed", {"protocol": "telnet", "host": "127.0.0.2", "transfer": {"host": "127.0.0.3", "username": "files"}})
    binding = manager.target_check_binding("routed")
    opened = []

    @asynccontextmanager
    async def file_login(cfg, *, file_channel):
        opened.append((cfg["host"], cfg["username"], file_channel))
        yield object()

    monkeypatch.setattr(transports, "ssh_connection", file_login)
    service.connected("routed", binding, "file")
    sampled = (await service.refresh("routed"))["summary"]
    assert sampled["state"] == "file_only" and sampled["system_logins"] is None
    assert sampled["state_label"] == "仅文件可用"
    assert opened == [("127.0.0.3", "files", True)] and not calls
    manager.config.put("routed", {"host": "127.0.0.4"})
    service.connected("routed", binding, "terminal")
    assert service.status("routed")["summary"]["state"] == "never_connected"


async def test_file_fingerprint_failure_exposes_only_the_affected_ssh_route(monitor, monkeypatch):
    service, manager, _, _ = monitor
    manager.config.put("files", {"protocol": "telnet", "host": "127.0.0.2",
                                 "transfer": {"host": "127.0.0.3", "jump": {"host": "127.0.0.4"}}})
    binding = manager.target_check_binding("files")

    @asynccontextmanager
    async def file_login(cfg, *, file_channel):
        if file_channel:
            raise RemoteError("host_key_untrusted", "Fixture key changed",
                              {"diagnostic": {"route": "jump", "trace": "private transport diagnostic"}})
        yield object()

    monkeypatch.setattr(transports, "ssh_connection", file_login)
    service.connected("files", binding, "file")
    summary = (await service.refresh("files"))["summary"]
    assert summary["channel"] == "file" and summary["state"] == "trust_required"
    assert summary["recovery"] == {"channel": "file", "action": "verify_identity", "route": "jump"}
    assert summary["channels"]["terminal"]["error"] is None
    assert summary["channels"]["file"]["error"] == {
        "code": "host_key_untrusted", "message": "Fixture key changed", "route": "jump",
    }


async def test_new_login_supersedes_an_older_failure_and_backoff(monitor, monkeypatch):
    service, manager, _, _ = monitor
    entered, release = asyncio.Event(), asyncio.Event()
    binding = manager.target_check_binding("lab")
    generation = binding["target_generation"]
    service.connected("lab", binding)
    _, record = service._load("lab")
    record["failures"] = 5
    service._save("lab", binding, record)
    service.next_due[generation] = time.monotonic() + 300

    async def old_attempt(cfg, command, timeout):
        entered.set()
        await release.wait()
        raise RemoteError("authentication_failed", "Earlier attempt failed")

    monkeypatch.setattr(transports, "run_command", old_attempt)
    sample = asyncio.create_task(service.refresh("lab"))
    await asyncio.wait_for(entered.wait(), 2)
    service.connected("lab", binding)
    release.set()
    assert (await sample)["summary"]["state"] == "online"
    assert service.next_due[generation] <= time.monotonic() + 15
    assert service.events("lab")["events"] == [] and service._load("lab")[1]["snapshot"] == {}


async def test_old_history_restores_only_success_for_exact_current_binding(tmp_path):
    home = tmp_path / "legacy"
    manager = Manager(home)
    for name in ("diagnosed", "used", "different", "saved", "failed"):
        manager.config.put(name, {"host": "127.0.0.1", "shell": "posix"})
    for name in ("diagnosed", "failed"):
        b = manager.target_check_binding(name)
        manager.store.put({"id": "inspect-" + name, "kind": "target_inspection", "target": name, **b,
                           "connection": {"connected": name == "diagnosed"}, "checked_at": 100})
    for name in ("used", "different"):
        b = manager.target_check_binding(name)
        manager.store.put({"id": "session-" + name, "kind": "session", "target": name, **b,
                           "state": "closed", "created_at": 120})
    manager.config.put("different", {"host": "127.0.0.2"})
    manager.store.db.execute("DROP TABLE monitor_connections")
    manager.store.db.commit()
    await manager.close()
    manager = Manager(home)
    try:
        for name, confirmed in (("used", 120), ("diagnosed", 100)):
            row = manager.monitoring.status(name)["summary"]
            assert row["enrolled"] and row["last_confirmed_at"] == confirmed and row["state"] == "stale"
        for name in ("different", "saved", "failed"):
            assert not manager.monitoring.status(name)["summary"]["enrolled"]
        assert sorted(n for n, _ in manager.monitoring.evidence.monitored_targets()) == ["diagnosed", "used"]
    finally:
        await manager.close()


async def test_deleting_target_cancels_inflight_sample_and_reused_name_is_idle(monitor):
    service, manager, state, calls = monitor
    generation = manager.target_check_binding("lab")["target_generation"]
    state["wait"] = asyncio.Event()
    sample = asyncio.create_task(service.refresh("lab"))
    async with asyncio.timeout(3):
        while not calls:
            await asyncio.sleep(.01)
    await manager.target_remove("lab")
    with pytest.raises(RemoteError) as exc:
        await sample
    assert exc.value.code == "target_binding_changed" and generation not in service.tasks
    manager.config.put("lab", {"host": "127.0.0.2"})
    assert service.status("lab")["summary"]["state"] == "never_connected" and service.events("lab")["events"] == []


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

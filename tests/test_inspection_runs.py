"""Live diagnosis, independent login feedback, and durable observation."""
import asyncio
import sqlite3
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock

import pytest
import telnetlib3

from remote_mng.core import Manager
from remote_mng.errors import RemoteError
from remote_mng.inspection_runs import inspection_run_id
from remote_mng.target_environment import get_environment


@pytest.fixture
async def manager(tmp_path):
    mgr = Manager(tmp_path / "manager")
    mgr.config.put("lab", {"protocol": "telnet", "shell": "posix", "host": "127.0.0.1"})
    yield mgr
    if not mgr.closing:
        await mgr.close()


def rows(snapshot):
    return {row["name"]: row for row in snapshot["stages"]}


async def test_same_request_observes_timed_stages_and_survives_a_lost_response(manager, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()
    now = [32.]
    monkeypatch.setattr("remote_mng.inspection_runs.monotonic", lambda: now[0])

    async def login(target, cfg, resources, *, need_terminal):
        now[0] += .25
        return {"connected": True}, None

    async def environment(directory):
        entered.set()
        await release.wait()
        return {"shell": "posix", "linux": True, "missing_tools": [], "helper_present": True}

    count = AsyncMock(side_effect=login)
    monkeypatch.setattr(manager, "open_check_connection", count)
    monkeypatch.setattr("remote_mng.diagnostics.JobClient.environment", AsyncMock(side_effect=environment))
    monkeypatch.setattr("remote_mng.diagnostics.JobClient.inspect", AsyncMock(return_value={
        "supported": True, "protocol": 1, "storage_protocol": 1, "log_rotation": True}))
    monkeypatch.setattr("remote_mng.diagnostics.JobClient.health", AsyncMock(side_effect=RemoteError("storage_unknown", "Cannot read storage")))
    params = {"target": "lab", "request_id": "original"}
    a, b = await asyncio.gather(*(manager.dispatch("target.inspect.start", params) for _ in range(2)))
    assert a["id"] == b["id"] == inspection_run_id("lab", "original") and a["state"] == "running"
    await asyncio.wait_for(entered.wait(), 2)
    now[0] += .5
    live = await manager.dispatch("target.inspect.get", {"id": a["id"]})
    stages = rows(live)
    assert live["state"] == "running" and live["elapsed_ms"] == 750
    assert stages["connection"] == {"name": "connection", "state": "pass", "elapsed_ms": 250}
    assert stages["environment"] == {"name": "environment", "state": "running", "elapsed_ms": 500}
    assert stages["helper"]["state"] == "pending"
    release.set()
    await asyncio.gather(*manager.tasks)
    final = await manager.dispatch("target.inspect.start", params)
    assert final["state"] == "succeeded" and final["elapsed_ms"] == 750
    assert final["result"]["stages"] == final["stages"] and final["result"]["state"] == "needs_attention"
    assert rows(final)["helper"]["state"] == "pass" and rows(final)["helper_storage"]["state"] == "warning"
    assert rows(final)["sftp"] == {"name": "sftp", "state": "not_checked", "elapsed_ms": None}
    assert not final["result"]["job_ready"] and count.await_count == 1
    with pytest.raises(RemoteError, match="different directory"):
        await manager.dispatch("target.inspect.start", {**params, "directory": "/tmp"})


async def test_login_failure_skips_capability_probes_and_replay_does_not_contact_new_device(manager, monkeypatch):
    failure = AsyncMock(side_effect=RemoteError("authentication_failed", "Unable to authenticate"))
    monkeypatch.setattr(manager, "open_check_connection", failure)
    started = manager.inspections.start("lab", "offline")
    await asyncio.gather(*manager.tasks)
    done = manager.inspections.get(started["id"])
    assert rows(done)["connection"]["state"] == "fail"
    assert all(rows(done)[stage]["state"] == "not_checked" for stage in ("environment", "helper", "helper_storage", "sftp"))
    manager.config.put("lab", {"host": "example.invalid"})
    expected = {"expected_target_generation": done["target_generation"],
                "expected_target_config_fingerprint": done["target_config_fingerprint"]}
    assert manager.inspections.start("lab", "offline", **expected) == {**done, "binding_current": False}
    with pytest.raises(RemoteError) as error:
        manager.inspections.start("lab", "different", **expected)
    assert error.value.code == "target_binding_changed"
    with pytest.raises(RemoteError) as error:
        await manager.dispatch("target.check", {"target": "lab", **expected})
    assert error.value.code == "target_binding_changed"
    with pytest.raises(RemoteError) as error:
        manager.inspections.start("lab", "different", expected_target_generation=done["target_generation"])
    assert error.value.code == "invalid_params"
    assert failure.await_count == 1
    # A local receipt read cannot select an arbitrary resource.
    with pytest.raises(RemoteError) as error:
        manager.inspections.get(get_environment(manager, "lab")["target_generation"])
    assert error.value.code == "not_found"


async def test_pending_start_does_not_use_a_replaced_target(manager, monkeypatch):
    login = AsyncMock()
    monkeypatch.setattr(manager, "open_check_connection", login)
    queued = manager.inspections.start("lab", "queued")
    manager.config.put("lab", {"host": "example.invalid"})
    await asyncio.gather(*manager.tasks)
    final = manager.inspections.get(queued["id"])
    assert final["state"] == "failed" and final["error"]["code"] == "target_binding_changed"
    assert final["target_generation"] == queued["target_generation"]
    login.assert_not_awaited()


async def test_silent_sftp_peer_finishes_with_a_warning_and_releases_connection(manager, monkeypatch):
    manager.config.put("lab", {"host": "example.invalid", "protocol": "telnet", "shell": "unknown",
                               "transfer": {"host": "files.invalid"}})
    terminal = AsyncMock(conn=None, diagnostic=None, login_tail="iBMC:/>")
    terminal.write.side_effect = OSError("private peer details")
    monkeypatch.setattr("remote_mng.transports.open_terminal", AsyncMock(return_value=terminal))
    monkeypatch.setattr("remote_mng.transports._transfer_target", lambda cfg: {**cfg, "connect_timeout": 0.02})
    closed = asyncio.Event()

    @asynccontextmanager
    async def subsystem():
        await asyncio.Future()
        yield

    @asynccontextmanager
    async def ssh(cfg, file_channel):
        assert file_channel
        try:
            yield Mock(start_sftp_client=subsystem)
        finally:
            closed.set()

    monkeypatch.setattr("remote_mng.transports.ssh_connection", ssh)
    run = manager.inspections.start("lab", "sftp")
    await asyncio.wait_for(asyncio.gather(*manager.tasks), 1)
    final = manager.inspections.get(run["id"])
    assert final["state"] == "succeeded" and final["result"]["state"] == "needs_attention"
    assert rows(final)["connection"]["state"] == "pass"
    assert rows(final)["environment"]["state"] == "unknown" and rows(final)["environment"]["elapsed_ms"] is not None
    assert final["result"]["environment"]["entry"]["value"] == "management_cli" and "private peer details" not in str(final)
    assert closed.is_set() and rows(final)["sftp"]["state"] == "warning"
    assert rows(final)["sftp"]["elapsed_ms"] >= 15
    assert next(c for c in final["result"]["checks"] if c["name"] == "sftp")["code"] == "timeout"


async def test_telnet_login_is_visible_while_the_same_bmc_terminal_is_waiting_for_version(manager, monkeypatch):
    queried, respond = asyncio.Event(), asyncio.Event()
    now = [4.]
    monkeypatch.setattr("remote_mng.inspection_runs.monotonic", lambda: now[0])
    connections = []
    async def shell(reader, writer):
        connections.append(True)
        try:
            writer.write("iBMC:/>")
            await writer.drain()
            assert (await reader.readline()).strip() == "ipmcget -d version"
            queried.set()
            await respond.wait()
            writer.write("Product Name: Huawei iBMC\r\nActive iBMC Version: (U1)2.76\r\niBMC:/>")
            await writer.drain()
        finally:
            writer.close()

    server = await telnetlib3.create_server("127.0.0.1", 0, shell=shell, connect_maxwait=.05)
    try:
        manager.config.put("lab", {"host": "127.0.0.1", "port": server.sockets[0].getsockname()[1], "protocol": "telnet", "shell": "auto"})
        started = manager.inspections.start("lab", "bmc")
        await asyncio.wait_for(queried.wait(), 3)
        now[0] += .4
        live = rows(manager.inspections.get(started["id"]))
        assert live["connection"]["state"] == "pass" and live["connection"]["elapsed_ms"] == 0
        assert live["environment"] == {"name": "environment", "state": "running", "elapsed_ms": 400}
        respond.set()
        await asyncio.gather(*manager.tasks)
        final = manager.inspections.get(started["id"])
        assert len(connections) == 1 and final["result"]["environment"]["firmware"]["value"] == "(U1)2.76"
        assert rows(final)["environment"]["state"] == "pass" and rows(final)["helper"]["state"] == "not_checked"
    finally:
        respond.set()
        server.close()
        await server.wait_closed()


async def test_hard_restart_preserves_stage_evidence_without_restarting(manager, tmp_path, monkeypatch):
    active, finish = asyncio.Event(), asyncio.Event()
    async def login(target, cfg, resources, *, need_terminal):
        active.set()
        await finish.wait()
        raise RemoteError("authentication_failed", "Login failed")
    monkeypatch.setattr(manager, "open_check_connection", login)
    initial = manager.inspections.start("lab", "restart")
    await asyncio.wait_for(active.wait(), 2)
    home = tmp_path / "resumed"
    home.mkdir()
    with sqlite3.connect(home / "state.sqlite3") as backup:
        manager.store.db.backup(backup)
    backup.close()
    restored = Manager(home)
    try:
        record = restored.inspections.start("lab", "restart")
        assert record["id"] == initial["id"] and record["state"] == "unknown"
        assert record["reason"] == "local_manager_restarted"
        assert rows(record)["connection"]["state"] == "unknown"
        assert rows(record)["connection"]["elapsed_ms"] is None and rows(record)["sftp"]["state"] == "not_checked"
    finally:
        finish.set()
        await restored.close()


async def test_quick_ssh_login_returns_before_cleanup_and_shutdown_drains_it(manager, monkeypatch):
    opened, draining, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()
    manager.config.put("lab", {"host": "example.invalid"})

    @asynccontextmanager
    async def connection(cfg):
        opened.set()
        try:
            yield Mock()
        finally:
            draining.set()
            await finish.wait()

    monkeypatch.setattr("remote_mng.transports.ssh_connection", connection)
    result = await asyncio.wait_for(manager.target_check("lab"), 1)
    await asyncio.wait_for(draining.wait(), 1)
    assert result["connected"] and result["elapsed_ms"] >= 0 and opened.is_set()
    assert len(manager.connection_cleanups) == 1
    shutdown = asyncio.create_task(manager.close())
    await asyncio.sleep(0)
    assert not shutdown.done()
    finish.set()
    await asyncio.wait_for(shutdown, 2)
    assert not manager.connection_cleanups

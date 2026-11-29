"""Removal freezes remote work and confirms release of owned local resources."""
# ruff: noqa: F811 -- pytest resolves imported loopback fixtures by name.
import asyncio
import copy
import json
from types import SimpleNamespace

import pytest

from remote_mng import transports
from remote_mng.core import Manager, Session
from remote_mng.errors import RemoteError
from remote_mng.redact import Redactor
from test_transports import ssh_target, telnet_target  # noqa: F401
from test_transport_v03 import endpoints, proxy  # noqa: F401
from test_core_review import QueueTerminal
from test_device_cache_cleanup import add_cache
from remote_mng.console_files import ensure_console_files


@pytest.fixture
async def manager(tmp_path):
    value = Manager(tmp_path / "state")
    value.config.put("lab", {"host": "example.invalid"})
    try:
        yield value
    finally:
        await value.close()


async def preview(manager):
    return await manager.console.call("target.delete", {"name": "lab", "expected_revision":
        manager.config._revision(manager.config.read())})


async def remove(manager, plan=None, **options):
    plan = plan or await preview(manager)
    return await manager.console.call("target.delete", {"name": "lab", "expected_revision": plan["revision"],
        "plan_id": plan["plan_id"], "dry_run": False, **options})


@pytest.mark.parametrize("method", ["job.install", "job.health", "job.status", "job.list", "job.logs", "job.cleanup",
                                    "target.check", "file.list"])
async def test_inflight_remote_rpc_blocks_delete_until_actual_completion(manager, monkeypatch, method):
    entered, release = asyncio.Event(), asyncio.Event()
    async def remote(*args, **kwargs):
        entered.set()
        await release.wait()
        return {"state": "succeeded", "installed": True}
    manager.jobs = lambda _: SimpleNamespace(install=remote, health=remote, status=remote, list=remote,
                                             logs=remote, cleanup=remote)
    if method == "target.check":
        async def connect(*args, **kwargs):
            await remote()
            class Connection:
                def get_server_host_key(self):
                    return SimpleNamespace(get_fingerprint=lambda: "synthetic")
            return Connection()
        async def close(*args):
            pass
        monkeypatch.setattr(transports, "connect_ssh", connect)
        monkeypatch.setattr(transports, "_close_ssh", close)
    elif method == "file.list":
        monkeypatch.setattr(transports, "list_remote_files", remote)
    params = {"target": "lab"}
    if method in {"job.status", "job.logs"}:
        params["job_id"] = "known"
    if method == "job.cleanup":
        params["job_ids"] = ["known"]
    task = asyncio.create_task(manager.dispatch(method, params))
    try:
        await entered.wait()
        plan = await preview(manager)
        assert any(item["kind"] == "remote_operation" and item["method"] == method for item in plan["blockers"])
        with pytest.raises(RemoteError) as blocked:
            await remove(manager, plan)
        assert blocked.value.code == "target_in_use"
        assert "lab" in manager.config.read()["targets"]
    finally:
        release.set()
        await task
    assert not manager.lifecycle.activity_tasks()
    assert (await remove(manager))["cleanup"]["local_complete"]


async def test_freeze_prevents_new_connection_while_old_session_is_closing(manager, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()
    class Terminal(QueueTerminal):
        async def close(self):
            entered.set()
            await release.wait()
            await super().close()
    terminal = Terminal()
    current = Session("session", terminal, Redactor([]))
    manager.sessions[current.id] = current
    manager.store.put({"id": current.id, "kind": "session", "target": "lab", "state": "open"})
    plan = await preview(manager)
    deleting = asyncio.create_task(remove(manager, plan, close_sessions=True))
    try:
        await entered.wait()
        with pytest.raises(RemoteError) as frozen:
            await manager.file_list("lab")
        assert frozen.value.code == "target_deleting"
        with pytest.raises(RemoteError) as frozen:
            await manager.session_open("lab")
        assert frozen.value.code == "target_deleting"
    finally:
        release.set()
    assert (await deleting)["cleanup"]["local_complete"]


async def test_loopback_ssh_jump_close_joins_both_connections_and_observer(manager, ssh_target, endpoints):
    target, _ = ssh_target
    (_, jump), _ = endpoints
    manager.config.put("lab", {**target, "jump": jump})
    opened = await manager.session_open("lab")
    session = manager.sessions[opened["id"]]
    connection = session.terminal.conn
    jump_connection = connection._rmg_jump
    waiter = asyncio.create_task(manager.session_wait(session.id, "never", timeout=60))
    await asyncio.sleep(0)
    result = await remove(manager, close_sessions=True)
    assert result["cleanup"]["local_complete"]
    assert result["cleanup"]["runtime_released"]["observers"] == 1
    assert waiter.cancelled() and session.pump.done()
    assert connection.is_closed() and jump_connection.is_closed()
    assert not manager.sessions and not manager.session_observers
    assert session.token is None and session.control_expires_at is None


@pytest.mark.parametrize("kind", ["http", "socks5"])
async def test_loopback_proxy_socket_is_closed_before_delete_success(manager, ssh_target, kind):
    target, _ = ssh_target
    async with proxy(kind, []) as route:
        manager.config.put("lab", {**target, "proxy": route})
        opened = await manager.session_open("lab")
        terminal = manager.sessions[opened["id"]].terminal
        connection = terminal.conn
        sock = connection.get_extra_info("socket")
        result = await remove(manager, close_sessions=True)
        assert result["cleanup"]["local_complete"] and connection.is_closed()
        assert sock.fileno() == -1


async def test_loopback_telnet_writer_and_pump_are_closed_before_delete_success(manager, telnet_target):
    manager.config.put("lab", telnet_target)
    opened = await manager.session_open("lab")
    session = manager.sessions[opened["id"]]
    writer = session.terminal.writer
    result = await remove(manager, close_sessions=True)
    assert result["cleanup"]["local_complete"] and writer.connection_closed
    assert session.pump.done() and not manager.sessions


@pytest.mark.parametrize("confirm", [True, False])
async def test_telnet_timeout_aborts_and_requires_close_confirmation(monkeypatch, confirm):
    monkeypatch.setattr(transports, "_CLOSE_TIMEOUT", .1)
    monkeypatch.setattr(transports, "_ABORT_TIMEOUT", .2)
    closed = asyncio.Event()
    class Writer:
        def __init__(self):
            self.abort_called = False
            self.transport = self
        def close(self):
            pass
        def abort(self):
            self.abort_called = True
            if confirm:
                closed.set()
        async def wait_closed(self):
            await closed.wait()
    writer = Writer()
    terminal = transports.Terminal(None, writer)
    if confirm:
        result = await terminal.close()
        assert result["forced"] and result["closed"]
    else:
        with pytest.raises(RemoteError) as error:
            await terminal.close()
        assert error.value.code == "connection_close_unconfirmed"
        assert not terminal._closed
        closed.set()
        assert (await terminal.close())["closed"]
    assert writer.abort_called


async def test_failed_connection_cleanup_keeps_device_and_is_retryable(manager):
    class Terminal:
        broken = True
        async def close(self):
            if self.broken:
                raise RemoteError("connection_close_unconfirmed", "synthetic close failure")
    terminal = Terminal()
    session = Session("session", terminal, Redactor([]))
    manager.sessions[session.id] = session
    manager.store.put({"id": session.id, "kind": "session", "target": "lab", "state": "open"})
    with pytest.raises(RemoteError) as error:
        await remove(manager, close_sessions=True)
    assert error.value.code == "target_cleanup_incomplete"
    assert error.value.details["removed"] is False and not error.value.details["cleanup"]["local_complete"]
    assert "lab" in manager.config.read()["targets"]
    terminal.broken = False
    assert (await remove(manager, close_sessions=True))["cleanup"]["local_complete"]


async def test_file_cleanup_failure_preserves_target_and_request_evidence(manager, monkeypatch):
    service = ensure_console_files(manager)
    cache_id, operation_id, _ = add_cache(manager, service)
    original = service.cleanup_target
    def fail(*args, **kwargs):
        raise RemoteError("file_cache_cleanup_failed", "synthetic failure", {
            "cache_cleanup": {**service.preview_target("lab", manager.lifecycle.current("lab", allow_deleting=True)),
                              "errors": [{"cache_id": cache_id, "code": "file_cleanup_failed"}]}})
    monkeypatch.setattr(service, "cleanup_target", fail)
    with pytest.raises(RemoteError) as error:
        await remove(manager)
    assert error.value.code == "target_cleanup_incomplete"
    assert not error.value.details["cleanup"]["local_complete"]
    assert "lab" in manager.config.read()["targets"]
    assert service.path(cache_id).exists()
    monkeypatch.setattr(service, "cleanup_target", original)
    result = await remove(manager)
    assert result["cleanup"]["files"]["deleted_count"] == 1
    assert not service.path(cache_id).exists()
    assert manager.store.get(operation_id)["state"] == "succeeded"


async def test_paused_control_is_released_without_affecting_other_device(manager):
    manager.config.put("other", {"host": "other.invalid"})
    manager.testing._pause("lab", "explicit_pause")
    manager.testing._pause("other", "explicit_pause")
    result = await remove(manager)
    assert result["cleanup"]["runtime_released"]["testing_controls"] == 1
    manager.config.put("lab", {"host": "replacement.invalid"})
    assert manager.testing._control("lab")["paused"] is False
    assert manager.testing._control("other")["paused"] is True


async def delete_via(manager, entrypoint, *, dry_run=False):
    if entrypoint == "cli_rpc":
        return await manager.target_remove("lab", dry_run=dry_run)
    if entrypoint == "direct_config":
        assert not dry_run
        return manager.config.remove("lab")
    config = copy.deepcopy(manager.config.read())
    del config["targets"]["lab"]
    params = {"expected_revision": manager.config._revision(manager.config.read()), "dry_run": dry_run}
    if entrypoint == "import":
        params["config"] = config
    else:
        params["backup"] = "0" * 16 + "-" + "1" * 8 + ".json"
        path = manager.config.home / "config-backups" / params["backup"]
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(config), encoding="utf-8")
    return await manager.console.call("config." + entrypoint, params)


@pytest.mark.parametrize("entrypoint", ["cli_rpc", "direct_config", "import", "restore"])
async def test_every_device_removal_entrypoint_cleans_cache_and_releases_pause_after_commit(manager, entrypoint):
    service = ensure_console_files(manager)
    cache_id, operation_id, _ = add_cache(manager, service)
    manager.testing._pause("lab", "explicit_pause")
    manager.console.administration.probes["owned"] = {"name": "lab"}
    manager.console.administration.probes["unrelated"] = {"name": "other"}
    if entrypoint != "direct_config":
        await delete_via(manager, entrypoint, dry_run=True)
        assert service.path(cache_id).exists() and manager.testing._control("lab")["paused"]
    result = await delete_via(manager, entrypoint)
    cleanup = result.get("cleanup") or result["removed_target_cleanup"]["lab"]
    assert cleanup["local_complete"] and cleanup["files"]["deleted_count"] == 1
    assert not service.path(cache_id).exists() and "lab" not in manager.config.read()["targets"]
    assert manager.store.get(operation_id)["state"] == "succeeded"
    assert not manager.testing._control("lab")["paused"]
    assert set(manager.console.administration.probes) == {"unrelated"}


@pytest.mark.parametrize("entrypoint", ["cli_rpc", "direct_config", "import", "restore"])
async def test_config_commit_failure_preserves_pause_and_device_after_cache_cleanup(manager, monkeypatch, entrypoint):
    from remote_mng import administration, config
    service = ensure_console_files(manager)
    cache_id, operation_id, _ = add_cache(manager, service)
    manager.testing._pause("lab", "explicit_pause")
    original = manager.config.path.read_bytes()
    module = config if entrypoint == "direct_config" else administration
    actual_write = module.atomic_json
    def fail_config(path, data):
        if path == manager.config.path:
            raise OSError("synthetic config commit failure")
        return actual_write(path, data)
    monkeypatch.setattr(module, "atomic_json", fail_config)
    with pytest.raises(RemoteError) as failed:
        await delete_via(manager, entrypoint)
    assert failed.value.code == "target_cleanup_incomplete"
    assert not failed.value.details["removed"]
    assert not failed.value.details["cleanup"]["local_complete"]
    assert failed.value.details["cleanup"]["files"]["deleted_count"] == 1
    assert manager.config.path.read_bytes() == original
    assert manager.testing._control("lab")["paused"]
    assert manager.store.get(operation_id)["state"] == "succeeded"
    assert not service.path(cache_id).exists()
    monkeypatch.setattr(module, "atomic_json", actual_write)
    await delete_via(manager, entrypoint)
    assert "lab" not in manager.config.read()["targets"]
    assert not manager.testing._control("lab")["paused"]


@pytest.mark.parametrize("entrypoint", ["cli_rpc", "direct_config", "import", "restore"])
async def test_alternate_remove_entrypoints_never_bypass_active_connection_guards(manager, entrypoint):
    session = Session("active", QueueTerminal(), Redactor([]))
    manager.sessions[session.id] = session
    manager.store.put({"id": session.id, "kind": "session", "target": "lab", "state": "open"})
    service = ensure_console_files(manager)
    cache_id, _, _ = add_cache(manager, service)
    with pytest.raises(RemoteError) as blocked:
        await delete_via(manager, entrypoint)
    assert blocked.value.code == "target_in_use"
    assert "lab" in manager.config.read()["targets"] and service.path(cache_id).exists()

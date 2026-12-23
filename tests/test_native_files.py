"""Agent file workspace and recovery paths without a browser or console credentials."""
import asyncio
import hashlib
import json
from pathlib import Path

import pytest

from remote_mng import agent_actions, mcp_server, transports
from remote_mng.client import Client
from remote_mng.console_files import ensure_console_files
from remote_mng.core import Manager
from remote_mng.errors import RemoteError
from remote_mng.session_identity import caller_scope
from test_cli_mcp import _run_cli, _wait_stopped, fake_client  # noqa: F401
from test_transports import ssh_target  # noqa: F401


async def test_relay_real_cli_restart_and_mcp_same_receipt(tmp_path, ssh_target):  # noqa: F811
    target, remote = ssh_target
    home = tmp_path / "file-manager"
    client = Client(home=home, autostart=False)
    source = remote / "包 file.bin"
    source.write_bytes(b"source")
    destination = remote / "in"
    destination.mkdir()
    (destination / source.name).write_bytes(b"old")
    try:
        assert (await _run_cli(home, "server", "start"))[0] == 0
        for name in ("build", "board"):
            await client.call("target.put", {"name": name, "config": target})
        listing = await client.call("file.list", {"target": "build"})
        receiving = await client.call("file.list", {"target": "board"})
        args = ("--client-id", "files-test", "file", "relay", "build", "/" + source.name, "board",
                "/in/", "--request-id", "first", "--revision", listing["config_revision"], "--wait",
                "--wait-timeout", "10", "--source-generation", listing["target_generation"],
                "--source-fingerprint", listing["target_config_fingerprint"],
                "--target-generation", receiving["target_generation"],
                "--target-fingerprint", receiving["target_config_fingerprint"])
        code, invalid = await _run_cli(home, *args[:-2])
        assert code and invalid["error"]["code"] == "invalid_params"
        code, pending = await _run_cli(home, *args)
        assert code == 2 and pending["state"] == "waiting", pending
        op = pending["operation_id"]
        raw = await client.call("operation.request.get", {"request_id": "first"})
        assert raw["created_by"]["id"] == "files-test" and raw["source"] != "developer_console"
        assert agent_actions.compact(raw)["next"] == "file status"
        assert (await _run_cli(home, *args))[1]["duplicate"] is True
        assert (await _run_cli(home, "file", "request-get", "first"))[1] == pending
        assert (await _run_cli(home, "file", "history", "--query", "build"))[1]["transfers"] == [pending]
        source.write_bytes(b"changed after conflict")
        await client.call("server.stop", {})
        await _wait_stopped(client)
        assert (await _run_cli(home, "server", "start"))[0] == 0
        server = mcp_server.create_server(home=home, client_id="files-test")
        result = await server.call_tool("file_status", {"operation_id": op})
        assert result.structured_content == pending
        code, stale = await _run_cli(home, "file", "resolve", op, "overwrite", "--conflict-id", "0" * 32)
        assert code and stale["error"]["code"] == "relay_conflict_changed"
        code, final = await _run_cli(home, "file", "resolve", op, "keep", "--conflict-id",
                                     pending["conflict"]["id"], "--wait", "--wait-timeout", "10")
        assert code == 0 and final["state"] == "succeeded", final
        assert final["operation_id"] == op and final["result"]["sha256"] == hashlib.sha256(b"source").hexdigest()
        assert (destination / "包 file (2).bin").read_bytes() == b"source"
        assert (destination / source.name).read_bytes() == b"old"
    finally:
        if await client.healthy(client.info()):
            await client.call("server.stop", {})
            await _wait_stopped(client)


@pytest.mark.parametrize("replaced", ["build", "board"])
async def test_relay_rejects_recreated_peer_even_when_config_is_identical(tmp_path, replaced, monkeypatch):
    manager = Manager(tmp_path)
    config = {"host": "loopback.example", "username": "developer"}
    calls = []

    async def unexpected_transfer(*args, **kwargs):
        calls.append(kwargs["direction"])

    monkeypatch.setattr(transports, "transfer", unexpected_transfer)
    try:
        for name in ("build", "board"):
            manager.config.put(name, config)
        # Normalize sections managed by device removal before reading the hash.
        manager.config.remove(replaced)
        manager.config.put(replaced, config)
        revision = ensure_console_files(manager).revision()
        bindings = {}
        for peer, name in (("source", "build"), ("target", "board")):
            binding = manager.target_check_binding(name)
            bindings[f"expected_{peer}_generation"] = binding["target_generation"]
            bindings[f"expected_{peer}_config_fingerprint"] = binding["target_config_fingerprint"]
        params = {"source_target": "build", "source_remote_path": "/pkg", "target": "board",
                  "remote_path": "/in/", "request_id": "one", "expected_revision": revision}
        for missing in bindings:
            incomplete = {name: value for name, value in bindings.items() if name != missing}
            with pytest.raises(RemoteError) as error:
                await manager.dispatch("file.relay", {**params, **incomplete})
            assert error.value.code == "invalid_params"
        manager.config.remove(replaced)
        manager.config.put(replaced, config)
        assert ensure_console_files(manager).revision() == revision
        with pytest.raises(RemoteError) as error:
            await manager.dispatch("file.relay", {**params, **bindings})
        assert error.value.code == "target_binding_changed"
        assert not calls and not manager.store.list("transfer")
    finally:
        await manager.close()


async def test_cached_save_new_file_only_and_review_cleanup(tmp_path, ssh_target):  # noqa: F811
    target, remote = ssh_target
    manager = Manager(tmp_path / "saved")
    manager.config.put("board", target)
    files = ensure_console_files(manager)
    try:
        preview = await manager.dispatch("file.cleanup")
        (remote / "report.txt").write_bytes(b"report")
        receipt = await files.start({"request_id": "download-1", "target": "board", "direction": "download",
                                     "remote_path": "/report.txt", "expected_revision": files.revision()})
        op = receipt["operation_id"]
        assert (await manager.operation_wait(op, wait=8))["state"] == "succeeded"
        (remote / "report.txt").write_bytes(b"replacement")
        saved = tmp_path / "copy.txt"
        params = {"operation_id": op, "local_path": str(saved)}
        result = await manager.dispatch("file.save", params)
        assert saved.read_bytes() == b"report" and result["verification"] == "sha256"
        with pytest.raises(RemoteError) as error:
            await manager.dispatch("file.save", params)
        assert error.value.code == "already_exists"
        files.path(files.owner(op)["cache_id"]).write_bytes(b"edited")
        with pytest.raises(RemoteError) as error:
            await manager.dispatch("file.save", {**params, "local_path": str(tmp_path / "edited.txt")})
        assert error.value.code == "source_changed" and not (tmp_path / "edited.txt").exists()
        async with asyncio.timeout(3):
            while files.reserved:
                await asyncio.sleep(0.05)
        with pytest.raises(RemoteError) as error:
            await manager.dispatch("file.cleanup", {"apply": True, "expected_plan": preview["plan_id"]})
        assert error.value.code == "file_cache_cleanup_conflict"
        current = await manager.dispatch("file.cleanup")
        assert current["eligible_count"] == 1
        with files.download(op):
            assert (await manager.dispatch("file.cleanup"))["eligible_count"] == 0
        cleared = await manager.dispatch("file.cleanup", {"apply": True, "expected_plan": current["plan_id"]})
        assert cleared["removed_files"] == 1 and saved.read_bytes() == b"report"
        status = await manager.dispatch("file.request.get", {"request_id": "download-1"})
        assert not status["can_download"] and status["cache_expired"]
        assert "local_path" not in json.dumps(status)
    finally:
        await manager.close()


@pytest.mark.parametrize("mode", ["retry", "cancel", "unknown"])
async def test_no_replay_after_conflict_cancel_or_ambiguous_delivery(tmp_path, monkeypatch, mode):
    manager = Manager(tmp_path)
    for name in ("build", "board"):
        manager.config.put(name, {"host": name + ".example", "username": "developer"})
    calls = []
    writing = asyncio.Event()

    async def transfer(config, local, path, *, direction, **params):
        calls.append(direction)
        if direction == "download":
            Path(local).write_bytes(b"original")
        elif len(calls) == 2:
            writing.set()
            if mode == "retry":
                raise RemoteError("connection_refused", "refused", {"diagnostic": {"business_input": "not_sent"}})
            if mode == "unknown":
                raise RemoteError("connection_lost", "unknown")
            await asyncio.Event().wait()
        return {"bytes": 8, "sha256": hashlib.sha256(b"original").hexdigest(), "verification": "sha256"}

    monkeypatch.setattr(transports, "transfer", transfer)
    params = {"target": "board", "remote_path": "/in/", "source_target": "build",
              "source_remote_path": "/out/app", "request_id": "relay-1"}
    try:
        with pytest.raises(RemoteError) as error:
            await manager.dispatch("file.relay", {**params, "expected_revision": "obsolete"})
        assert error.value.code == "config_conflict" and not calls
        with caller_scope({"kind": "agent", "id": "original"}):
            first = await manager.dispatch("file.relay", params)
        op = first["operation_id"]
        with caller_scope({"kind": "agent", "id": "different"}), pytest.raises(RemoteError) as error:
            await manager.dispatch("file.relay", params)
        assert error.value.code == "request_conflict"
        await asyncio.wait_for(writing.wait(), 2)
        if mode == "cancel":
            await manager.dispatch("file.cancel", {"operation_id": op})
        await manager.operation_wait(op, wait=3)
        receipt = await manager.dispatch("file.status", {"operation_id": op})
        retry = {"operation_id": op, "attempt": 2}
        if mode == "retry":
            assert receipt["retryable"] == {"attempt": 2}
            await manager.dispatch("file.retry", retry)
            assert (await manager.operation_wait(op, wait=3))["state"] == "succeeded"
            assert (await manager.dispatch("file.retry", retry))["state"] == "succeeded"
            assert calls == ["download", "upload", "upload"]
        else:
            assert receipt["state"] == "unknown"
            with pytest.raises(RemoteError) as error:
                await manager.dispatch("file.retry", retry)
            assert error.value.code == "relay_retry_unavailable" and calls == ["download", "upload"]
    finally:
        await manager.close()


async def test_file_journal_keeps_missing_receipt_unknown_and_never_replays(tmp_path, monkeypatch):
    client = Client(tmp_path / "isolated")
    client.caller = {"kind": "agent", "id": "file-owner", "name": "tester"}
    methods = []

    async def unavailable(method, params):
        methods.append(method)
        if method == "file.relay":
            raise RemoteError("daemon_unreachable", "lost")
        raise RemoteError("not_found", "missing")

    monkeypatch.setattr(client, "_call", unavailable)
    with pytest.raises(RemoteError) as error:
        await client.call("file.relay", {"source_target": "build", "source_remote_path": "/pkg",
                                         "target": "board", "remote_path": "/tmp/"})
    rid = error.value.details["request_id"]
    missing = await client.call("file.request.get", {"request_id": rid})
    assert missing["state"] == "unknown" and missing["reason"] == "manager_receipt_not_found"
    assert methods == ["file.relay", "file.request.get"]


async def test_mcp_file_methods_use_typed_domain_actions(fake_client):  # noqa: F811
    server = mcp_server.create_server()
    tools = {tool.name: tool for tool in await server.list_tools()}
    for action in ("status", "history", "request_get"):
        assert tools["file_" + action].annotations.read_only_hint
    for action in ("relay", "retry", "resolve", "cancel", "save", "cleanup"):
        assert tools["file_" + action].annotations.destructive_hint
    arguments = {"source_target": "build", "source_remote_path": "/pkg", "target": "board",
                 "remote_path": "/in/", "request_id": "first"}
    await server.call_tool("file_relay", arguments)
    reviewed = {**arguments, "expected_source_generation": "sg", "expected_source_config_fingerprint": "sf",
                "expected_target_generation": "tg", "expected_target_config_fingerprint": "tf"}
    await server.call_tool("file_relay", reviewed)
    await server.call_tool("file_request_get", {"request_id": "first"})
    assert fake_client.calls == [("file.relay", {**arguments, "expected_revision": None}),
                                 ("file.relay", {**reviewed, "expected_revision": None}),
                                 ("file.request.get", {"request_id": "first"})]

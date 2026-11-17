"""Exercise recoverable starts, file destination identity, and cursor recovery."""
# ruff: noqa: F811 -- pytest injects the imported fixtures.
import asyncio
from contextlib import nullcontext
import os
from pathlib import Path

import pytest

from remote_mng import cli, mcp_server, transports
from remote_mng.core import Manager
from remote_mng.errors import RemoteError
from test_cli_mcp import fake_client  # noqa: F401
from test_core import finished, manager  # noqa: F401
from test_transports import ssh_target  # noqa: F401


@pytest.mark.parametrize("method,entry", [
    ("exec.start", "run_command"), ("transfer.start", "transfer"), ("session.open", "open_terminal"),
])
async def test_concurrent_starts_only_dispatch_once_and_receipt_never_controls(manager, monkeypatch, tmp_path, method, entry):
    send = getattr(transports, entry)
    entered, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def delayed(*args, **kwargs):
        nonlocal calls
        calls += 1
        entered.set()
        await release.wait()
        return await send(*args, **kwargs)

    monkeypatch.setattr(transports, entry, delayed)
    params = {"target": "lab", "request_id": "caller-intent"}
    if method == "exec.start":
        params["command"] = "check-result"
    elif method == "transfer.start":
        source = tmp_path / "payload"
        source.write_bytes(b"test")
        params.update(local_path=str(source), remote_path="/payload")
    with pytest.raises(RemoteError, match="Unknown"):
        await manager.dispatch("operation.request.get", {"request_id": params["request_id"]})
    first = asyncio.create_task(manager.dispatch(method, params))
    await asyncio.wait_for(entered.wait(), 5)
    try:
        duplicate = await manager.dispatch(method, params)
        receipt = await manager.dispatch("operation.request.get", {"request_id": params["request_id"]})
        assert receipt["id"] == duplicate["id"] and duplicate["duplicate"] and calls == 1
        assert receipt["state"] == "running" and receipt["target_generation"]
        assert "control_token" not in duplicate and "control_token" not in receipt
    finally:
        release.set()
    original = await first
    assert original["id"] == receipt["id"]
    if method == "session.open":
        assert original["control_token"]
        await manager.session_close(original["id"], original["control_token"])
    else:
        result = await finished(manager, original["id"])
        assert result["state"] in {"failed", "succeeded"}
    final = await manager.dispatch(method, params)
    assert final["duplicate"] and final["id"] == original["id"] and calls == 1 and "control_token" not in final
    changed = {**params, ("remote_path" if method == "transfer.start" else "command"): "/different"}
    with pytest.raises(RemoteError) as conflict:
        await manager.dispatch(method, changed)
    assert conflict.value.code == "request_conflict" and calls == 1


async def test_lost_open_ack_is_queryable_after_restart_and_target_replacement(tmp_path, monkeypatch):
    home = tmp_path / "state"
    args = {"target": "lab", "request_id": "open-persisted"}
    calls = 0

    async def lost(*args, **kwargs):
        nonlocal calls
        calls += 1
        raise RemoteError("connection_lost", "Opening acknowledgement lost", {"outcome": "unknown"})

    monkeypatch.setattr(transports, "open_terminal", lost)
    manager = Manager(home)
    try:
        manager.config.put("lab", {"host": "127.0.0.1"})
        with pytest.raises(RemoteError) as failure:
            await manager.dispatch("session.open", args)
        assert failure.value.details["request_id"] == args["request_id"]
        resource = failure.value.details["operation_id"]
    finally:
        await manager.close()
    second = Manager(home)
    try:
        receipt = await second.dispatch("session.open", args)
        assert receipt["id"] == resource and receipt["duplicate"] and receipt["state"] == "unknown"
        second.config.put("lab", {"host": "127.0.0.2"})
        with pytest.raises(RemoteError) as changed:
            await second.dispatch("session.open", args)
        assert changed.value.code == "target_binding_changed"
        historical = await second.dispatch("operation.request.get", {"request_id": args["request_id"]})
        assert historical["id"] == resource and "control_token" not in historical and calls == 1
    finally:
        await second.close()


@pytest.mark.parametrize("method,adapter", [
    ("exec.start", "run_command"), ("transfer.start", "transfer"), ("session.open", "open_terminal"),
])
async def test_lost_reply_on_identical_concurrent_starts_still_identifies_each(manager, monkeypatch, tmp_path, method, adapter):
    calls = 0
    original = getattr(transports, adapter)

    async def count(*args, **kwargs):
        nonlocal calls
        calls += 1
        return await original(*args, **kwargs)

    monkeypatch.setattr(transports, adapter, count)
    params = {"target": "lab"}
    if method == "exec.start":
        params["command"] = "check-result"
    elif method == "transfer.start":
        source = tmp_path / "payload"
        source.write_bytes(b"intent")
        params.update(local_path=str(source), remote_path="/concurrent", overwrite=True)

    async def drop_reply(rid):
        await manager.dispatch(method, {**params, "request_id": rid})
        raise ConnectionAbortedError("Injected loss just before returning the start response")

    # Neither caller sees its server-generated ID or terminal lease.
    outcomes = await asyncio.gather(*(drop_reply(rid) for rid in ("intent-a", "intent-b")), return_exceptions=True)
    assert all(isinstance(outcome, ConnectionAbortedError) for outcome in outcomes)
    resources = []
    for rid in ("intent-a", "intent-b"):
        receipt = await manager.dispatch("operation.request.get", {"request_id": rid})
        retry = await manager.dispatch(method, {**params, "request_id": rid})
        assert receipt["request_id"] == rid and retry["duplicate"] and retry["id"] == receipt["id"]
        assert "control_token" not in receipt and "control_token" not in retry
        if method != "session.open":
            await finished(manager, receipt["id"])
        resources.append(receipt["id"])
    assert len(set(resources)) == calls == 2


@pytest.mark.parametrize("config,expected", [
    ({"protocol": "ssh", "port": 2222}, ("127.0.0.1", 2222, "terminal")),
    ({"protocol": "ssh", "port": 2222, "login_steps": [{"expect": "menu"}],
      "transfer": {"host": "files.local", "username": "files"}}, ("files.local", 22, "files")),
    ({"protocol": "telnet", "port": 2323, "transfer": {"host": "files.local", "port": 2233,
                                                       "username": "files"}}, ("files.local", 2233, "files")),
])
async def test_reviewed_file_destination_matches_execution_resolver(manager, config, expected):
    manager.config.put("reviewed", {"host": "127.0.0.1", "username": "terminal", **config})
    snapshot = await manager.console.administration.state()
    ui = next(item for item in snapshot["targets"] if item["name"] == "reviewed")["file_endpoint"]
    assert await manager.dispatch("file.endpoint", {"target": "reviewed"}) == ui
    actual = transports._transfer_target(manager.config.target("reviewed", "transfer"))
    assert (actual["host"], actual.get("port", 22), actual["username"]) == expected
    assert (ui["host"], ui["port"], ui["username"]) == expected
    assert set(ui) == {"protocol", "host", "port", "username", "available"}


async def test_transfer_paths_reject_relative_and_linked_targets_before_dispatch(manager, tmp_path, monkeypatch):
    count = 0

    async def unexpected(*args, **kwargs):
        nonlocal count
        count += 1

    monkeypatch.setattr(transports, "transfer", unexpected)
    base = tmp_path / "directory"
    base.mkdir()
    (base / "document").write_text("intact")
    link = tmp_path / "linked"
    if os.name == "nt":
        # Directory junctions require no administrator or Developer Mode privileges.
        import _winapi
        _winapi.CreateJunction(str(base), str(link))
    else:
        link.symlink_to(base, target_is_directory=True)
    for direction in ("download", "upload"):
        for value, code in (("relative", "invalid_path"), (str(link / "document"), "unsafe_path")):
            with pytest.raises(RemoteError) as invalid:
                await manager.dispatch("transfer.start", {"target": "lab", "direction": direction, "local_path": value,
                                       "remote_path": "/document", "overwrite": True, "request_id": "paths"})
            assert invalid.value.code == code
    assert count == 0 and (base / "document").read_text() == "intact"
    assert not manager.store.list("transfer")


def test_cli_resolves_relative_path_lexically_and_exposes_request_lookup(fake_client, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["file", "download", "lab", "/report", "output/report", "--request-id", "file1", "--json"]) == 0
    assert fake_client.calls[-1][1]["local_path"] == str(Path.cwd() / "output/report")
    assert fake_client.calls[-1][1]["request_id"] == "file1"
    assert cli.main(["operation", "request-get", "file1", "--json"]) == 0
    assert fake_client.calls[-1] == ("operation.request.get", {"request_id": "file1"})
    assert cli.main(["exec", "lab", "check-result", "--request-id", "exec1", "--json"]) == 0
    assert fake_client.calls[-1][1]["request_id"] == "exec1"
    assert cli.main(["session", "open", "lab", "--request-id", "session1", "--json"]) == 0
    assert fake_client.calls[-1][1]["request_id"] == "session1"


async def test_restart_during_open_preserves_unknown_request_without_replay(tmp_path):
    from remote_mng.start_requests import start_intent

    home = tmp_path / "state"
    first = Manager(home)
    try:
        first.config.put("lab", {"host": "127.0.0.1"})
        intent, old = start_intent(first, "session", "lab", "opening", [None, None, "agent", None])
        assert old is None
        pending = first.new_operation("session", "lab", **intent)
    finally:
        await first.close()
    second = Manager(home)
    try:
        retry = await second.dispatch("session.open", {"target": "lab", "request_id": "opening"})
        assert retry["duplicate"] and retry["state"] == "unknown" and retry["id"] == pending["id"]
        assert (await second.dispatch("operation.request.get", {"request_id": "opening"}))["reason"] == "local_manager_restarted"
    finally:
        await second.close()


def test_cli_can_pin_reviewed_terminal_identity(fake_client):
    assert cli.main(["session", "open", "lab", "--expected-generation", "reviewed-device",
                     "--expected-fingerprint", "reviewed-settings", "--json"]) == 0
    method, params = fake_client.calls[-1]
    assert method == "session.open"
    assert (params["expected_target_generation"], params["expected_target_config_fingerprint"]) == (
        "reviewed-device", "reviewed-settings")


async def test_mcp_exposes_shared_request_ids_and_read_only_lookups(fake_client):
    server = mcp_server.create_server()
    tools = {item.name: item for item in await server.list_tools()}
    for name, args in [("exec_start", {"command": "check-result"}), ("session_open", {}),
                       ("file_upload", {"local_path": "/src", "remote_path": "/dest"}),
                       ("file_download", {"remote_path": "/src", "local_path": "/dest"})]:
        assert "request_id" in tools[name].input_schema["properties"]
        await server.call_tool(name, {"target": "lab", "request_id": "original", **args})
        assert fake_client.calls[-1][1]["request_id"] == "original"
    binding = {"expected_target_generation": "reviewed-device", "expected_target_config_fingerprint": "reviewed-settings"}
    await server.call_tool("session_open", {"target": "lab", **binding})
    assert binding.items() <= fake_client.calls[-1][1].items()
    assert tools["operation_request_get"].annotations.read_only_hint and tools["file_endpoint"].annotations.read_only_hint
    await server.call_tool("operation_request_get", {"request_id": "original"})
    assert fake_client.calls[-1] == ("operation.request.get", {"request_id": "original"})


@pytest.mark.parametrize("rotated", [False, True])
async def test_attach_drains_closed_session_to_the_end_of_the_utf8_snapshot(manager, monkeypatch, capsys, rotated):
    record = manager.new_operation("session", "lab")
    content = "A" * 65535 + "结束" * 16000 + "\nEND\n"
    encoded_size = len(content.encode())
    monkeypatch.setenv("RMG_MAX_LOG_BYTES", str(2 * encoded_size))
    prefix = "x" * (encoded_size + 1) if rotated else ""
    manager.store.append(record["id"], prefix + content)
    manager.store.update(record["id"], state="disconnected")
    offsets = []

    class Attached:
        async def call(self, method, params):
            if method == "session.claim":
                return {"control_token": "test"}
            if method == "session.read":
                offsets.append(params["offset"])
                return manager.session_read(**params)
            assert method in {"session.resize", "session.release"}

    monkeypatch.setattr(cli, "_TerminalInput", lambda _: nullcontext())
    await cli.attach(Attached(), record["id"])
    displayed = capsys.readouterr()
    assert displayed.out == content and len(offsets) >= 3 and offsets[1] == len(prefix) + 65535
    assert displayed.err.count("Terminal output gap") == int(rotated)
    if rotated:
        assert f"Resuming at byte {len(prefix)}" in displayed.err

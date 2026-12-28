"""Browser-selected files use the real local HTTP and shared operation boundaries."""
# ruff: noqa: F811 -- pytest injects the imported protocol fixture.
import asyncio
import hashlib
import json
from pathlib import Path
import time

from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from remote_mng import console_files, transports
from remote_mng.console_files import ConsoleFiles, install_files_console
from remote_mng.core import Manager
from remote_mng.dashboard import install_dashboard
from remote_mng.errors import RemoteError
from test_transports import ssh_target  # noqa: F401


TOKEN = "file-console-" + "x" * 48


def headers(client):
    return {"Authorization": "Bearer " + TOKEN, "Origin": str(client.make_url("/")).rstrip("/")}


@pytest.fixture
async def files_ui(tmp_path, monkeypatch):
    manager = Manager(tmp_path)
    manager.config.put("lab", {"host": "lab.example", "username": "developer"})
    calls = []

    async def transfer(config, local, remote, **params):
        calls.append({"local": local, "remote": remote, **params})
        if params["direction"] == "download":
            Path(local).write_bytes(b"remote log\n")
        data = Path(local).read_bytes()
        params["progress"]({"bytes_transferred": len(data), "total_bytes": len(data), "phase": "completed", "path": remote})
        return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "verification": "sha256", "protocol": params["protocol"]}

    monkeypatch.setattr(transports, "transfer", transfer)
    app = web.Application()
    install_dashboard(app, manager, TOKEN, lambda: {})
    if not any(getattr(route.resource, "canonical", "") == "/ui/api/files/uploads" for route in app.router.routes()):
        install_files_console(app, manager)
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        yield client, manager, calls
    await manager.close()


async def post(env, path, body=None):
    client, _, _ = env
    return await client.post("/ui/api/files/" + path, json=body or {}, headers=headers(client))


async def stage(env, data=b"package bytes", name="package.tar.gz"):
    client, _, _ = env
    form = FormData(quote_fields=False)
    form.add_field("file", data, filename=name, content_type="application/octet-stream")
    return await client.post("/ui/api/files/uploads", data=form, headers=headers(client))


def intent(manager, **changes):
    return {"request_id": "file-request-1", "target": "lab", "direction": "download", "remote_path": "/tmp/log.txt",
            "expected_revision": manager.config._revision(manager.config.read()), **changes}


def relay_intent(manager, **changes):
    manager.config.put("archive", {"host": "archive.example", "username": "developer"})
    source = manager.target_check_binding("lab")
    target = manager.target_check_binding("archive")
    return intent(manager, direction="relay", target="archive", source_target="lab", source_remote_path="/out/package.tar.gz",
                  remote_path="/in/package.tar.gz", expected_source_generation=source["target_generation"],
                  expected_source_config_fingerprint=source["target_config_fingerprint"],
                  **{"expected_" + key: value for key, value in target.items()}, **changes)


async def finished(env, operation_id):
    _, manager, _ = env
    for _ in range(100):
        record = manager.store.get(operation_id)
        if record["state"] != "running":
            return record
        await asyncio.sleep(0.01)
    raise AssertionError("Transfer did not finish")


async def test_upload_download_share_records_without_local_path_disclosure(files_ui):
    client, manager, calls = files_ui
    response = await stage(files_ui, name="安装包.tar.gz")
    assert response.status == 200
    upload = (await response.json())["result"]
    assert upload["name"] == "安装包.tar.gz"
    assert upload["sha256"] == hashlib.sha256(b"package bytes").hexdigest()
    params = intent(manager, direction="upload", upload_id=upload["upload_id"], remote_path="/tmp/安装包.tar.gz")
    response = await post(files_ui, "transfers", params)
    assert response.status == 200
    operation = (await response.json())["result"]
    record = await finished(files_ui, operation["operation_id"])
    assert record["source"] == "developer_console" and record["direction"] == "upload"
    assert Path(calls[0]["local"]).parent == manager.config.home / "console-files"
    response = await post(files_ui, "transfers", intent(manager, request_id="download-1"))
    result = (await response.json())["result"]
    await finished(files_ui, result["operation_id"])
    response = await client.get("/ui/api/files/transfers", headers=headers(client))
    text = await response.text()
    assert str(manager.config.home) not in text and "local_path" not in text
    history = (await response.json())["result"]
    assert len(history["transfers"]) == 2 and history["limits"]["max_file_bytes"] == 512 * 1024 * 1024
    assert history["config_revision"] == params["expected_revision"]
    response = await post(files_ui, "transfers/" + result["operation_id"] + "/content")
    assert response.status == 200 and await response.read() == b"remote log\n"
    assert response.headers["Content-Type"] == "application/octet-stream"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert calls[-1]["max_bytes"] == console_files.MAX_FILE_BYTES


async def test_duplicates_are_observed_after_configuration_changes(files_ui):
    client, manager, calls = files_ui
    params = intent(manager)
    responses = await asyncio.gather(*(post(files_ui, "transfers", params) for _ in range(5)))
    ids = {(await response.json())["result"]["operation_id"] for response in responses}
    assert len(ids) == 1 and len(calls) == 1
    await finished(files_ui, ids.pop())
    manager.config.put("lab", {"host": "different.example"})
    response = await post(files_ui, "transfers", params)
    assert response.status == 200 and len(calls) == 1
    response = await post(files_ui, "transfers", {**params, "remote_path": "/tmp/another"})
    assert response.status == 400 and (await response.json())["error"]["code"] == "request_conflict"
    response = await client.get("/ui/api/files/requests/file-request-1", headers=headers(client))
    assert response.status == 200 and len(calls) == 1


async def test_relay_has_one_parent_receipt_and_live_progress(files_ui, monkeypatch):
    client, manager, calls = files_ui
    accepted_source = asyncio.Event()
    accepted_target = asyncio.Event()
    release_source = asyncio.Event()
    release_target = asyncio.Event()
    payload = b"private fixture bytes"
    digest = hashlib.sha256(payload).hexdigest()

    async def transfer(config, local, path, *, direction, progress, **params):
        calls.append((config["host"], path, direction))
        progress({"phase": "transferring", "bytes_transferred": 3, "total_bytes": len(payload)})
        if direction == "download":
            assert params["max_bytes"] == console_files.MAX_FILE_BYTES
            accepted_source.set()
            await release_source.wait()
            Path(local).write_bytes(payload)
        else:
            assert Path(local).read_bytes() == payload and params["conflict"] == "skip-identical"
            progress({"phase": "verifying", "bytes_transferred": len(payload), "total_bytes": len(payload)})
            accepted_target.set()
            await release_target.wait()
        return {"bytes": len(payload), "sha256": digest, "verification": "sha256"}

    monkeypatch.setattr(transports, "transfer", transfer)
    body = relay_intent(manager)
    response = await post(files_ui, "transfers", body)
    assert response.status == 200
    record = (await response.json())["result"]
    read = "/ui/api/files/transfers/" + record["operation_id"]
    await asyncio.wait_for(accepted_source.wait(), 3)
    current = (await (await client.get(read, headers=headers(client))).json())["result"]
    assert current["progress"] == {"phase": "reading", "bytes_transferred": 3, "total_bytes": len(payload)}
    assert current["source_target"] == "lab" and current["target"] == "archive"
    assert str(manager.config.home) not in json.dumps(current)
    assert manager.console_files.preview_target("lab", body["expected_source_generation"])["blockers"]
    release_source.set()
    await asyncio.wait_for(accepted_target.wait(), 3)
    current = (await (await client.get(read, headers=headers(client))).json())["result"]
    assert current["progress"]["phase"] == "verifying" and current["state"] == "running"
    duplicate = (await (await post(files_ui, "transfers", body)).json())["result"]
    assert record["operation_id"] == duplicate["operation_id"]
    release_target.set()
    final = await finished(files_ui, record["operation_id"])
    assert final["state"] == "succeeded" and final["result"]["sha256"] == digest
    history = (await (await client.get("/ui/api/files/transfers?query=lab", headers=headers(client))).json())["result"]
    assert [item["operation_id"] for item in history["transfers"]] == [record["operation_id"]]
    assert history["transfers"][0]["can_download"] is False
    request_url = "/ui/api/files/requests/" + body["request_id"]
    recovered = (await (await client.get(request_url, headers=headers(client))).json())["result"]
    assert recovered["state"] == "succeeded"
    assert calls == [("lab.example", "/out/package.tar.gz", "download"), ("archive.example", "/in/package.tar.gz", "upload")]
    assert not list(manager.console_files.root.glob("*.bin"))


@pytest.mark.parametrize("action", ["keep", "overwrite"])
async def test_relay_uses_pinned_cache_and_explicit_conflict_resolution(files_ui, monkeypatch, action):
    _, manager, calls = files_ui
    digest = hashlib.sha256(b"Original").hexdigest()
    other = hashlib.sha256(b"Other").hexdigest()

    async def transfer(config, local, path, *, direction, **params):
        calls.append((path, direction, params))
        if direction == "download":
            Path(local).write_bytes(b"Original")
        elif len(calls) == 2:
            raise RemoteError("content_conflict", "Name already exists", {"manifest": [
                {"error": {"details": {"destination_sha256": other, "destination_bytes": 5}}}
            ]})
        elif action == "keep" and len(calls) == 3:
            assert path == "/in/package (2).tar.gz"
            raise RemoteError("already_exists", "Other destination chosen concurrently")
        else:
            assert Path(local).read_bytes() == b"Original"
        return {"bytes": 8, "sha256": digest, "verification": "sha256"}

    monkeypatch.setattr(transports, "transfer", transfer)
    receipt = (await (await post(files_ui, "transfers", relay_intent(manager))).json())["result"]
    operation_id = receipt["operation_id"]
    waiting = await finished(files_ui, operation_id)
    assert waiting["state"] == "waiting"
    response = await post(files_ui, "cleanup")
    assert (await response.json())["result"]["removed_files"] == 0
    assert waiting["conflict"] == {
        "id": waiting["conflict"]["id"], "destination_sha256": other, "destination_bytes": 5,
        "destination_path": "/in/package.tar.gz", "source_sha256": digest, "source_bytes": 8,
        "copy_candidate": "/in/package (2).tar.gz",
    }
    resolver = "transfers/" + operation_id + "/resolve"
    invalid = await post(files_ui, resolver, {"conflict_id": "0" * 32, "action": action})
    assert invalid.status == 400
    decision = {"conflict_id": waiting["conflict"]["id"], "action": action}
    resolution = await post(files_ui, resolver, decision)
    assert resolution.status == 200
    finished_record = await finished(files_ui, operation_id)
    assert finished_record["state"] == "succeeded"
    assert sum(direction == "download" for _, direction, _ in calls) == 1
    if action == "overwrite":
        assert calls[-1][2]["expected_destination_sha256"] == other
        assert calls[-1][2]["expected_source_sha256"] == digest
    else:
        assert finished_record["remote_path"] == "/in/package (3).tar.gz"
    call_count = len(calls)
    duplicate = await post(files_ui, resolver, decision)
    assert (await duplicate.json())["result"]["state"] == "succeeded" and len(calls) == call_count
    assert not list(manager.console_files.root.glob("*.bin"))


async def test_relay_retries_only_a_definitely_unwritten_destination(files_ui, monkeypatch):
    _, manager, calls = files_ui
    digest = hashlib.sha256(b"Original").hexdigest()

    async def transfer(config, local, path, *, direction, **params):
        calls.append(direction)
        if direction == "download":
            Path(local).write_bytes(b"Original")
        elif len(calls) == 2:
            raise RemoteError("connection_refused", "Connection refused",
                              {"diagnostic": {"business_input": "not_sent"}})
        else:
            assert Path(local).read_bytes() == b"Original"
        return {"bytes": 8, "sha256": digest, "verification": "sha256"}

    monkeypatch.setattr(transports, "transfer", transfer)
    record = (await (await post(files_ui, "transfers", relay_intent(manager))).json())["result"]
    operation_id = record["operation_id"]
    failed = await finished(files_ui, operation_id)
    assert failed["state"] == "failed" and failed["retryable"] == {"attempt": 2}
    assert failed["error"]["details"]["target"] == "archive"
    path = "transfers/" + operation_id + "/retry"
    for _ in range(2):
        assert (await post(files_ui, path, failed["retryable"])).status == 200
    assert (await finished(files_ui, operation_id))["state"] == "succeeded"
    assert calls == ["download", "upload", "upload"]


async def test_relay_cancellation_while_reading_never_contacts_target(files_ui, monkeypatch):
    _, manager, calls = files_ui
    begun = asyncio.Event()

    async def transfer(config, local, path, *, direction, **params):
        calls.append(direction)
        begun.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(transports, "transfer", transfer)
    record = (await (await post(files_ui, "transfers", relay_intent(manager))).json())["result"]
    await asyncio.wait_for(begun.wait(), 3)
    response = await post(files_ui, "transfers/" + record["operation_id"] + "/cancel")
    assert response.status == 200
    assert (await finished(files_ui, record["operation_id"]))["state"] == "cancelled"
    assert calls == ["download"]


async def test_relay_rejects_mismatched_source_binding_before_any_transfer(files_ui):
    _, manager, calls = files_ui
    body = relay_intent(manager)
    body["expected_source_generation"] = body["expected_target_generation"]
    response = await post(files_ui, "transfers", body)
    assert response.status == 400
    error = (await response.json())["error"]
    assert error["code"] == "target_binding_changed" and error["details"]["target"] == "lab"
    assert calls == [] and not manager.store.list("transfer")


@pytest.mark.parametrize("exists", [False, True])
async def test_pinned_relay_cache_change_is_rejected_before_sftp_publication(tmp_path, ssh_target, exists):
    target, remote_root = ssh_target
    cached = tmp_path / "cache.bin"
    cached.write_bytes(b"changed content")
    destination = remote_root / "package.tar.gz"
    if exists:
        destination.write_bytes(b"changed content")
    expected_digest = hashlib.sha256(b"verified source content").hexdigest()
    with pytest.raises(RemoteError) as exc:
        await transports.transfer(target, str(cached), "/package.tar.gz", protocol="sftp",
                                  conflict="skip-identical", expected_source_sha256=expected_digest)
    assert exc.value.code == "source_changed"
    assert not list(remote_root.glob("*.partial"))
    if exists:
        assert destination.read_bytes() == b"changed content"
    else:
        assert not destination.exists()


async def test_stale_revision_does_not_transmit(files_ui):
    client, manager, calls = files_ui
    params = intent(manager)
    manager.config.put("lab", {"host": "changed.example"})
    response = await post(files_ui, "transfers", params)
    assert response.status == 400 and (await response.json())["error"]["code"] == "config_conflict"
    assert calls == []
    repeat = await post(files_ui, "transfers", params)
    assert (await repeat.json())["result"]["state"] == "failed" and calls == []
    history = await client.get("/ui/api/files/transfers", headers=headers(client))
    unbound = (await history.json())["result"]["transfers"][0]
    assert unbound["request_id"] == params["request_id"] and unbound["operation_id"] is None


@pytest.mark.parametrize("direction", ["upload", "download"])
async def test_same_name_replacement_after_review_cannot_receive_transfer(files_ui, direction):
    client, manager, calls = files_ui
    config = manager.config.read()["targets"]["lab"]
    # Normalize the empty monitoring/settings sections created by target cleanup.
    manager.config.remove("lab")
    manager.config.put("lab", config)
    binding = manager.target_check_binding("lab")
    params = intent(manager, direction=direction, **{"expected_" + k: v for k, v in binding.items()})
    manager.config.remove("lab")
    manager.config.put("lab", config)
    current = manager.target_check_binding("lab")
    assert current["target_generation"] != binding["target_generation"]
    assert manager.config._revision(manager.config.read()) == params["expected_revision"]
    if direction == "upload":
        # The browser can finish staging after the reviewed device has been replaced.
        params["upload_id"] = (await (await stage(files_ui)).json())["result"]["upload_id"]
    response = await post(files_ui, "transfers", params)
    assert response.status == 400 and (await response.json())["error"]["code"] == "target_binding_changed"
    url = "/ui/api/files/requests/" + params["request_id"]
    historical = (await (await client.get(url, headers=headers(client))).json())["result"]
    assert historical["state"] == "failed" and historical["operation_id"] is None and not calls

    fresh = {**params, "request_id": "confirmed-replacement", **{"expected_" + k: v for k, v in current.items()}}
    accepted = await post(files_ui, "transfers", fresh)
    assert accepted.status == 200
    original = (await accepted.json())["result"]["operation_id"]
    await finished(files_ui, original)
    manager.config.remove("lab")
    manager.config.put("lab", config)
    recovered = await client.get("/ui/api/files/requests/confirmed-replacement", headers=headers(client))
    assert (await recovered.json())["result"]["operation_id"] == original
    duplicate = await post(files_ui, "transfers", fresh)
    assert (await duplicate.json())["result"]["operation_id"] == original and len(calls) == 1


async def test_history_includes_unknown_request_before_operation_id_was_attached(files_ui):
    client, manager, calls = files_ui
    params = intent(manager)
    request_id = "console-file-request-" + hashlib.sha256(params["request_id"].encode()).hexdigest()
    manager.store.put({"id": request_id, "kind": "console_file_request", "state": "unknown", **params,
                       "name": "log.txt", "reason": "local_manager_restarted", "source": "developer_console"})
    response = await client.get("/ui/api/files/transfers", headers=headers(client))
    record = (await response.json())["result"]["transfers"][0]
    assert record["request_id"] == params["request_id"] and record["operation_id"] is None
    assert record["state"] == "unknown" and calls == []


@pytest.mark.parametrize("change", [
    {"local_path": "/etc/passwd"}, {"direction": "erase"}, {"remote_path": "relative.txt"},
    {"remote_path": "/tmp/../secrets"}, {"remote_path": "/tmp/a\ncommand"}, {"overwrite": "yes"},
    {"protocol": "telnet"}, {"expected_revision": None}, {"upload_id": "../../secrets"},
    {"expected_target_generation": "generation"}, {"expected_target_config_fingerprint": "fingerprint"},
    {"expected_target_generation": None, "expected_target_config_fingerprint": None},
])
async def test_invalid_intents_never_reach_shared_transfer(files_ui, change):
    _, manager, calls = files_ui
    response = await post(files_ui, "transfers", intent(manager, **change))
    assert response.status == 400 and calls == []


async def test_authentication_and_same_origin_apply_to_upload_and_content(files_ui):
    client, manager, calls = files_ui
    response = await client.post("/ui/api/files/transfers", json=intent(manager), headers={"Origin": str(client.make_url("/")).rstrip("/")})
    assert response.status == 401
    response = await client.post("/ui/api/files/uploads", data=b"x", headers={"Authorization": "Bearer " + TOKEN, "Origin": "https://hostile.example"})
    assert response.status == 403 and calls == []
    assert not (manager.config.home / "console-files").exists()


async def test_upload_limits_cleanup_partial_bytes_and_reject_extra_parts(files_ui, monkeypatch):
    client, manager, calls = files_ui
    monkeypatch.setattr(console_files, "MAX_FILE_BYTES", 4)
    response = await stage(files_ui, b"12345")
    assert response.status == 400 and (await response.json())["error"]["code"] == "file_too_large"
    assert list((manager.config.home / "console-files").iterdir()) == []
    assert all(record.get("removed") for record in manager.store.list("console_file_cache"))
    form = FormData()
    form.add_field("file", b"abc", filename="ok")
    form.add_field("local_path", "/etc/passwd")
    response = await client.post("/ui/api/files/uploads", data=form, headers=headers(client))
    assert response.status == 400 and list((manager.config.home / "console-files").iterdir()) == []
    assert calls == []


@pytest.mark.parametrize("name", ["../file", "a/b", "a\\b", ".."])
async def test_malicious_browser_filenames_are_not_used_as_local_paths(files_ui, name):
    response = await stage(files_ui, b"abc", name=name)
    assert response.status == 400


async def test_cache_quota_and_explicit_cleanup_preserve_history(files_ui, monkeypatch):
    client, manager, _ = files_ui
    monkeypatch.setattr(console_files, "MAX_FILE_BYTES", 4)
    monkeypatch.setattr(console_files, "CACHE_MAX_BYTES", 8)
    for _ in range(2):
        assert (await stage(files_ui, b"123")).status == 200
    response = await stage(files_ui, b"123")
    assert response.status == 400 and (await response.json())["error"]["code"] == "file_cache_full"
    unrelated = manager.config.home / "keep.txt"
    unrelated.write_text("keep")
    response = await post(files_ui, "cleanup")
    assert (await response.json())["result"]["removed_files"] == 2
    assert unrelated.read_text() == "keep"
    assert len(manager.store.list("console_file_cache")) == 2
    assert (await stage(files_ui, b"123")).status == 200
    response = await client.get("/ui/api/files/transfers", headers=headers(client))
    assert response.status == 200


async def test_cleanup_removes_download_capability_but_not_request_record(files_ui):
    client, manager, calls = files_ui
    params = intent(manager)
    response = await post(files_ui, "transfers", params)
    record = (await response.json())["result"]
    await finished(files_ui, record["operation_id"])
    await asyncio.sleep(0.25)  # bounded reservation watcher has observed the terminal state
    await post(files_ui, "cleanup")
    response = await client.get("/ui/api/files/requests/file-request-1", headers=headers(client))
    current = (await response.json())["result"]
    assert current["state"] == "succeeded" and current["cache_expired"] and not current["can_download"]
    response = await post(files_ui, "transfers/" + record["operation_id"] + "/content")
    assert response.status == 400
    assert (await post(files_ui, "transfers", params)).status == 200 and len(calls) == 1


async def test_agent_records_are_visible_but_arbitrary_local_paths_cannot_be_downloaded(files_ui):
    client, manager, _ = files_ui
    secret = manager.config.home / "private.txt"
    secret.write_text("PRIVATE_CONTENT")
    manager.store.put({"id": "agent-transfer", "kind": "transfer", "state": "succeeded", "direction": "download",
                       "target": "lab", "source": "cli_or_rpc", "local_path": str(secret), "remote_path": "/tmp/data",
                       "result": {"manifest": [{"local_path": str(secret)}]}, "error": {"message": str(secret)}})
    response = await client.get("/ui/api/files/transfers", headers=headers(client))
    text = await response.text()
    assert "PRIVATE_CONTENT" not in text and str(secret) not in text
    record = (await response.json())["result"]["transfers"][0]
    assert record["source"] == "cli_or_rpc" and not record["can_download"]
    response = await post(files_ui, "transfers/agent-transfer/content")
    assert response.status == 400


async def test_interrupted_submission_remains_queryable_without_replaying(tmp_path, monkeypatch):
    manager = Manager(tmp_path)
    manager.config.put("lab", {"host": "lab.example"})
    service = ConsoleFiles(manager)
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []
    async def dispatch(method, params):
        calls.append((method, params))
        entered.set()
        await release.wait()
        return manager.new_operation("transfer", "lab", direction="download", remote_path=params["remote_path"])
    monkeypatch.setattr(manager, "dispatch", dispatch)
    params = intent(manager)
    observing = asyncio.create_task(service.start(params))
    await entered.wait()
    observing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await observing
    release.set()
    for _ in range(10):
        await asyncio.sleep(0)
    result = await service.start(params)
    assert result["operation_id"] and len(calls) == 1
    manager.store.update(result["operation_id"], state="succeeded")
    await manager.close()


async def test_restart_with_persisted_intent_does_not_replay_and_orphan_cache_can_be_cleaned(tmp_path):
    manager = Manager(tmp_path)
    manager.config.put("lab", {"host": "lab.example"})
    params = intent(manager)
    params["protocol"], params["overwrite"] = "sftp", False
    key = "console-file-request-" + hashlib.sha256(params["request_id"].encode()).hexdigest()
    cache_id = "a" * 32
    service = ConsoleFiles(manager)
    service.path(cache_id).write_bytes(b"interrupted upload")
    manager.store.put({"id": "console-file-cache-" + cache_id, "kind": "console_file_cache", "state": "pending", "cache_id": cache_id})
    manager.store.put({"id": key, "kind": "console_file_request", "state": "pending", **params,
                       "cache_id": cache_id, "fingerprint": hashlib.sha256(json.dumps(params, sort_keys=True, ensure_ascii=False).encode()).hexdigest()})
    await manager.close()
    manager = Manager(tmp_path)
    service = ConsoleFiles(manager)
    result = await service.start(params)
    assert result["state"] == "unknown" and result["operation_id"] is None
    assert service.cleanup()["removed_files"] == 1
    assert manager.operation_list() == []
    await manager.close()


async def test_cache_symlink_cannot_disclose_external_file(files_ui):
    _, manager, _ = files_ui
    response = await post(files_ui, "transfers", intent(manager))
    operation_id = (await response.json())["result"]["operation_id"]
    record = await finished(files_ui, operation_id)
    path = Path(record["local_path"])
    path.unlink()
    external = manager.config.home / "outside.txt"
    external.write_text("EXTERNAL_SECRET")
    try:
        path.symlink_to(external)
    except OSError:
        pytest.skip("Creating symlinks requires developer mode or administrator rights on this Windows host")
    response = await post(files_ui, "transfers/" + operation_id + "/content")
    assert response.status == 400 and "EXTERNAL_SECRET" not in await response.text()
    await asyncio.sleep(0.25)
    await post(files_ui, "cleanup")
    assert external.read_text() == "EXTERNAL_SECRET"


async def test_expired_cache_is_reclaimed_and_current_active_upload_is_preserved(files_ui):
    _, manager, _ = files_ui
    response = await stage(files_ui)
    cache_id = (await response.json())["result"]["upload_id"]
    record = manager.store.get("console-file-cache-" + cache_id)
    manager.store.update(record["id"], created_at=time.time() - console_files.RETENTION_SECONDS - 1)
    service = ConsoleFiles(manager)
    service.reserved[cache_id] = console_files.MAX_FILE_BYTES
    assert service.cleanup(expired_only=True)["removed_files"] == 0
    service.reserved.clear()
    assert service.cleanup(expired_only=True)["removed_files"] == 1


async def test_concurrent_content_requests_keep_cache_reserved_until_last_reader(files_ui, monkeypatch):
    _, manager, _ = files_ui
    response = await post(files_ui, "transfers", intent(manager))
    operation_id = (await response.json())["result"]["operation_id"]
    await finished(files_ui, operation_id)
    service = ConsoleFiles(manager)
    cache_id = service.owner(operation_id)["cache_id"]
    releases = [asyncio.Event(), asyncio.Event()]
    readers = []
    class Stream:
        def __init__(self, **_kwargs):
            self.index = len(readers)
            readers.append(self)
        async def prepare(self, _request):
            await releases[self.index].wait()
        async def write(self, _data):
            pass
        async def write_eof(self):
            pass
    monkeypatch.setattr(console_files.web, "StreamResponse", Stream)
    first = asyncio.create_task(service.content(None, operation_id))
    second = asyncio.create_task(service.content(None, operation_id))
    for _ in range(10):
        await asyncio.sleep(0)
    assert service.serving[cache_id] == 2
    releases[0].set()
    await first
    assert service.serving[cache_id] == 1 and service.cleanup()["removed_files"] == 0
    releases[1].set()
    await second
    assert cache_id not in service.serving and service.cleanup()["removed_files"] == 1


async def test_real_ssh_http_roundtrip_listing_conflict_and_explicit_overwrite(tmp_path, ssh_target):
    target, remote_root = ssh_target
    manager = Manager(tmp_path / "manager")
    manager.config.put("lab", target)
    app = web.Application()
    install_dashboard(app, manager, TOKEN, lambda: {})
    if not any(getattr(route.resource, "canonical", "") == "/ui/api/files/uploads" for route in app.router.routes()):
        install_files_console(app, manager)
    try:
        async with TestClient(TestServer(app, host="127.0.0.1")) as client:
            env = client, manager, []
            data = "带空格的安装包 contents\n".encode()
            staged = (await (await stage(env, data, name="包 file.bin")).json())["result"]
            params = intent(manager, direction="upload", upload_id=staged["upload_id"], remote_path="/包 file.bin")
            accepted = (await (await post(env, "transfers", params)).json())["result"]
            upload = await finished(env, accepted["operation_id"])
            assert upload["state"] == "succeeded" and upload["result"]["sha256"] == hashlib.sha256(data).hexdigest()
            assert (remote_root / "包 file.bin").read_bytes() == data
            listing = await post(env, "list", {"target": "lab", "path": "/"})
            assert listing.status == 200
            listing = (await listing.json())["result"]
            assert any(entry["name"] == "包 file.bin" for entry in listing["entries"])
            assert listing["config_revision"] == params["expected_revision"]
            blocked = (await (await post(env, "transfers", {**params, "request_id": "same-path"})).json())["result"]
            failed = await finished(env, blocked["operation_id"])
            assert failed["state"] == "failed" and failed["error"]["code"] == "already_exists"
            assert (remote_root / "包 file.bin").read_bytes() == data
            replaced = (await (await post(env, "transfers", {**params, "request_id": "explicit-overwrite", "overwrite": True})).json())["result"]
            assert (await finished(env, replaced["operation_id"]))["state"] == "succeeded"
            downloaded = (await (await post(env, "transfers", intent(manager, request_id="download-real", remote_path="/包 file.bin"))).json())["result"]
            assert (await finished(env, downloaded["operation_id"]))["state"] == "succeeded"
            saved = await post(env, "transfers/" + downloaded["operation_id"] + "/content")
            assert saved.status == 200 and await saved.read() == data
    finally:
        await manager.close()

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

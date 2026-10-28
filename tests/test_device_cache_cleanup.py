"""Device deletion reclaims only exclusively owned, idle browser cache bytes."""
import asyncio
import hashlib
import json
from pathlib import Path
import uuid

import pytest

from remote_mng.console_files import ensure_console_files
from remote_mng.core import Manager
from remote_mng.errors import RemoteError


@pytest.fixture
async def cache_env(tmp_path):
    manager = Manager(tmp_path / "state")
    manager.config.put("lab", {"host": "lab.invalid"})
    manager.config.put("other", {"host": "other.invalid"})
    service = ensure_console_files(manager)
    try:
        yield manager, service, manager.lifecycle.current("lab")
    finally:
        await manager.close()


def add_cache(manager, service, *, cache_id=None, target="lab", generation=None,
              state="succeeded", direction="download", write=True, request_id=None):
    cache_id = cache_id or uuid.uuid4().hex
    operation_id = uuid.uuid4().hex
    request_id = request_id or "request-" + uuid.uuid4().hex
    params = {"request_id": request_id, "target": target, "direction": direction,
              "remote_path": "/tmp/output.bin", "protocol": "sftp", "overwrite": False,
              "expected_revision": service.revision()}
    if direction == "upload":
        params["upload_id"] = cache_id
    record_id = "console-file-cache-" + cache_id
    try:
        manager.store.get(record_id)
    except RemoteError:
        manager.store.put({"id": record_id, "kind": "console_file_cache", "state": "ready",
                           "cache_id": cache_id, "direction": direction, "name": "output.bin", "size": 5})
    if write:
        service.path(cache_id).write_bytes(b"cache")
    binding = {"target_generation": generation} if generation else {}
    manager.store.put({"id": operation_id, "kind": "transfer", "target": target, "direction": direction,
                       "remote_path": "/tmp/output.bin", "state": state, **binding})
    manager.store.put({"id": "console-file-request-" + hashlib.sha256(request_id.encode()).hexdigest(),
        "kind": "console_file_request", "state": "accepted", **params, **binding,
        "fingerprint": hashlib.sha256(json.dumps(params, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
        "cache_id": cache_id, "name": "output.bin", "operation_id": operation_id})
    return cache_id, operation_id, params


async def test_preview_does_not_create_cache_directory_and_missing_bytes_are_retryable(cache_env):
    manager, service, generation = cache_env
    cache_id, _, _ = add_cache(manager, service, write=False)
    assert not service.root.exists()
    plan = service.preview_target("lab", generation)
    assert plan["eligible_count"] == 1 and plan["eligible_bytes"] == 0
    assert not service.root.exists()
    result = service.cleanup_target("lab", generation, expected_plan=plan["plan_id"])
    assert result["deleted_count"] == 1 and result["deleted_files"] == 0
    assert not service.root.exists()
    assert manager.store.get("console-file-cache-" + cache_id)["removed"]
    assert service.cleanup_target("lab", generation)["deleted_count"] == 0


async def test_exclusive_cache_and_generated_partial_removed_but_history_dedup_remains(cache_env, monkeypatch):
    manager, service, generation = cache_env
    cache_id, operation_id, params = add_cache(manager, service)
    add_cache(manager, service, cache_id=cache_id, write=False)
    partial = service.path(cache_id).with_name(cache_id + ".bin.remote-mng-" + uuid.uuid4().hex + ".partial")
    partial.write_bytes(b"partial")
    unsubmitted = uuid.uuid4().hex
    service.path(unsubmitted).write_bytes(b"unsubmitted")
    manager.store.put({"id": "console-file-cache-" + unsubmitted, "kind": "console_file_cache",
                       "cache_id": unsubmitted, "state": "ready", "direction": "upload"})
    unrelated = service.root / "user-file.txt"
    unrelated.write_text("preserve", encoding="utf-8")
    manager.store.append(operation_id, "preserved transfer evidence")
    original_requests = manager.store.list("console_file_request")
    result = service.cleanup_target("lab", generation)
    assert result["deleted_count"] == 1 and result["deleted_files"] == 2 and result["deleted_bytes"] == 12
    assert not service.path(cache_id).exists() and not partial.exists()
    assert service.path(unsubmitted).read_bytes() == b"unsubmitted"
    assert unrelated.read_text() == "preserve"
    assert manager.store.list("console_file_request") == original_requests
    assert manager.store.read(operation_id)["data"] == "preserved transfer evidence"

    async def forbidden(*args, **kwargs):
        raise AssertionError("A duplicate must not send another transfer")
    monkeypatch.setattr(manager, "dispatch", forbidden)
    duplicate = await service.start(params)
    assert duplicate["operation_id"] == operation_id
    assert duplicate["state"] == "succeeded" and duplicate["cache_expired"]


@pytest.mark.parametrize("target,old_generation,state", [
    ("other", None, "succeeded"), ("other", None, "running"), ("lab", "old-device-generation", "succeeded")])
async def test_shared_upload_across_current_or_historical_device_is_retained(cache_env, target, old_generation, state):
    manager, service, generation = cache_env
    cache_id, _, _ = add_cache(manager, service, direction="upload")
    add_cache(manager, service, cache_id=cache_id, target=target, generation=old_generation,
              direction="upload", state=state, write=False)
    plan = service.preview_target("lab", generation)
    assert plan["eligible_count"] == 0 and not plan["blockers"]
    assert [item["reason"] for item in plan["retained"]] == ["shared"]
    assert service.cleanup_target("lab", generation)["deleted_count"] == 0
    assert service.path(cache_id).read_bytes() == b"cache"


@pytest.mark.parametrize("activity", ["reserved", "serving", "running_operation", "request_task"])
async def test_owned_active_cache_blocks_whole_cleanup_before_any_unlink(cache_env, activity):
    manager, service, generation = cache_env
    idle, _, _ = add_cache(manager, service)
    cache_id, operation_id, params = add_cache(manager, service)
    if activity == "running_operation":
        manager.store.update(operation_id, state="running")
    elif activity == "request_task":
        service.requests[service.request_record(params["request_id"])["id"]] = object()
    else:
        getattr(service, activity)[cache_id] = 1
    plan = service.preview_target("lab", generation)
    assert any(item["id"] == cache_id and item["state"] == "active" for item in plan["blockers"])
    with pytest.raises(RemoteError) as error:
        service.cleanup_target("lab", generation)
    assert error.value.code == "file_cache_in_use"
    assert error.value.details["cache_cleanup"]["deleted_count"] == 0
    assert service.path(idle).exists() and service.path(cache_id).exists()


async def test_new_reader_invalidates_reviewed_plan_before_unlink(cache_env):
    manager, service, generation = cache_env
    cache_id, _, _ = add_cache(manager, service)
    plan = service.preview_target("lab", generation)
    service.serving[cache_id] = 1
    with pytest.raises(RemoteError) as error:
        service.cleanup_target("lab", generation, expected_plan=plan["plan_id"])
    assert error.value.code == "file_cache_cleanup_conflict"
    assert service.path(cache_id).exists()


@pytest.mark.parametrize("abnormal", ["directory", "unknown_partial", "invalid_id", "missing_operation"])
async def test_unsafe_or_uncertain_ownership_never_deletes_paths(cache_env, abnormal):
    manager, service, generation = cache_env
    cache_id, _, params = add_cache(manager, service, cache_id="../outside" if abnormal == "invalid_id" else None,
                                     write=abnormal != "invalid_id")
    if abnormal == "directory":
        service.path(cache_id).unlink()
        service.path(cache_id).mkdir()
    elif abnormal == "unknown_partial":
        (service.root / (cache_id + ".bin.remote-mng-user-added.partial")).write_text("preserve")
    elif abnormal == "missing_operation":
        request = service.request_record(params["request_id"])
        manager.store.update(request["id"], operation_id="missing-operation")
    plan = service.preview_target("lab", generation)
    assert plan["eligible_count"] == 0
    if abnormal == "missing_operation":
        assert plan["retained"][0]["reason"] == "ownership_unknown"
        assert service.cleanup_target("lab", generation)["deleted_count"] == 0
    else:
        assert plan["blockers"][0]["state"] == "unsafe_path"
        with pytest.raises(RemoteError) as error:
            service.cleanup_target("lab", generation)
        assert error.value.code == "file_cache_cleanup_unsafe"
    if abnormal != "invalid_id":
        assert service.path(cache_id).exists()


async def test_symlink_never_follows_or_removes_external_file(cache_env):
    manager, service, generation = cache_env
    cache_id, _, _ = add_cache(manager, service)
    path = service.path(cache_id)
    path.unlink()
    external = manager.config.home / "external.txt"
    external.write_text("preserve")
    try:
        path.symlink_to(external)
    except OSError:
        pytest.skip("Windows host requires permission to create symlinks")
    assert service.preview_target("lab", generation)["blockers"]
    with pytest.raises(RemoteError):
        service.cleanup_target("lab", generation)
    assert external.read_text() == "preserve" and path.is_symlink()


async def test_partial_failure_reports_real_progress_and_retry_does_not_repeat_transfer(cache_env, monkeypatch):
    manager, service, generation = cache_env
    first, _, _ = add_cache(manager, service, cache_id="a" * 32)
    second, operation_id, params = add_cache(manager, service, cache_id="b" * 32)
    actual_unlink = Path.unlink
    def fail_one(path, *args, **kwargs):
        if path.name == second + ".bin":
            raise PermissionError("synthetic denial")
        return actual_unlink(path, *args, **kwargs)
    monkeypatch.setattr(Path, "unlink", fail_one)
    with pytest.raises(RemoteError) as error:
        service.cleanup_target("lab", generation)
    assert error.value.code == "file_cache_cleanup_failed"
    partial = error.value.details["cache_cleanup"]
    assert partial["deleted_count"] == 1 and partial["deleted_bytes"] == 5
    assert partial["errors"] == [{"cache_id": second, "code": "file_cleanup_failed"}]
    assert not service.path(first).exists() and service.path(second).exists()
    assert manager.config.target("lab")["host"] == "lab.invalid"
    monkeypatch.setattr(Path, "unlink", actual_unlink)
    retried = service.cleanup_target("lab", generation)
    assert retried["deleted_count"] == 1 and not service.path(second).exists()
    assert (await service.start(params))["operation_id"] == operation_id


async def test_shared_service_preserves_real_download_reader_reservation(cache_env, monkeypatch):
    from remote_mng import console_files
    from aiohttp import web
    manager, service, generation = cache_env
    cache_id, operation_id, _ = add_cache(manager, service)
    entered, release = asyncio.Event(), asyncio.Event()
    class Stream:
        def __init__(self, **kwargs):
            pass
        async def prepare(self, request):
            entered.set()
            await release.wait()
        async def write(self, data):
            pass
        async def write_eof(self):
            pass
    monkeypatch.setattr(console_files.web, "StreamResponse", Stream)
    # Installing the real routes must reuse, not replace, live reservation maps.
    app = web.Application()
    console_files.install_files_console(app, manager)
    assert ensure_console_files(manager) is service
    serving = asyncio.create_task(service.content(None, operation_id))
    try:
        await entered.wait()
        assert ensure_console_files(manager).preview_target("lab", generation)["blockers"]
        with pytest.raises(RemoteError):
            service.cleanup_target("lab", generation)
    finally:
        release.set()
        await serving
    assert cache_id not in service.serving
    assert service.cleanup_target("lab", generation)["deleted_count"] == 1

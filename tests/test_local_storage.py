import json
from pathlib import Path
import sqlite3
import time
import uuid

import pytest

from remote_mng.core import Manager
from remote_mng.errors import RemoteError
from remote_mng.local_storage import LocalStorage


async def test_preview_and_apply_retain_uncertain_task_evidence_and_log_end(tmp_path):
    manager = Manager(tmp_path)
    store = manager.store
    try:
        before = time.time() - 45 * 86400
        ids = [uuid.uuid4().hex for _ in range(4)]
        for id, state, end in zip(ids, ["succeeded", "unknown", "failed", "succeeded"], [before, before, before, time.time()]):
            store.put({"id": id, "kind": "exec", "state": state, "finished_at": end})
            store.append(id, b"terminal output")
        with store.db:
            store.db.execute("INSERT INTO taskbook_steps VALUES (?,?,?)", ("active-task", "original-step",
                json.dumps({"resource": {"id": ids[2]}})))
        service = LocalStorage(store)
        result = await service.cleanup()
        assert result["eligible_streams"] == 1 and result["bytes_by_area"]["logs"] == 60
        assert len(result["examples"]) == 1 and result["examples"][0]["id"] == ids[0]
        with pytest.raises(RemoteError, match="Refresh"):
            await service.cleanup(apply=True, expected_plan="wrong")
        assert store.read(ids[0], "stdout")["data"] == "terminal output"
        cleaned = await service.cleanup(apply=True, expected_plan=result["plan_id"])
        assert cleaned["released_bytes"] == 15
        remaining = await service.cleanup()
        assert remaining["bytes_by_area"]["logs"] == 45 and remaining["eligible_bytes"] == 0
        assert store.read(ids[0], "stdout")["gap"] and store.read(ids[0], "stdout")["next_offset"] == 15
        for id in ids[1:]:
            assert store.read(id, "stdout")["data"] == "terminal output"
    finally:
        await manager.close()


async def test_denied_unlink_leaves_old_cursor_and_preview_available(tmp_path, monkeypatch):
    manager = Manager(tmp_path)
    try:
        ident = uuid.uuid4().hex
        manager.store.put({"id": ident, "kind": "exec", "state": "succeeded", "finished_at": 1})
        manager.store.append(ident, b"retained")
        service = LocalStorage(manager.store)
        preview = await service.cleanup()
        log = manager.store.path(ident, "stdout")
        unlink = Path.unlink

        def denied(path, *args, **kwargs):
            if path == log:
                raise PermissionError("fixture")
            return unlink(path, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", denied)
        with pytest.raises(RemoteError) as error:
            await service.cleanup(apply=True, expected_plan=preview["plan_id"])
        assert error.value.details["released_bytes"] == 0
        assert manager.store.read(ident, "stdout")["data"] == "retained"
        assert (await service.cleanup())["plan_id"] == preview["plan_id"]
    finally:
        await manager.close()


async def test_task_attached_after_inventory_keeps_its_original_log(tmp_path, monkeypatch):
    from remote_mng import local_storage

    manager = Manager(tmp_path)
    try:
        ident = uuid.uuid4().hex
        manager.store.put({"id": ident, "kind": "exec", "state": "succeeded", "finished_at": 1})
        manager.store.append(ident, b"task evidence")
        service = LocalStorage(manager.store)
        preview = await service.cleanup()
        inventory = local_storage._inventory

        def attach_after_scan(home, days):
            snapshot = inventory(home, days)
            db = sqlite3.connect(home / "state.sqlite3")
            try:
                with db:
                    db.execute("INSERT INTO taskbook_steps VALUES (?,?,?)",
                               ("task", "step", json.dumps({"resource": {"id": ident}})))
            finally:
                db.close()
            return snapshot

        monkeypatch.setattr(local_storage, "_inventory", attach_after_scan)
        with pytest.raises(RemoteError) as error:
            await service.cleanup(apply=True, expected_plan=preview["plan_id"])
        assert error.value.code == "storage_plan_changed" and error.value.details["released_bytes"] == 0
        assert manager.store.read(ident, "stdout")["data"] == "task evidence"
    finally:
        await manager.close()

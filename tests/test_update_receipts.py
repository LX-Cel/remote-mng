"""Large update histories remain queryable through activation, rollback and recovery."""
# ruff: noqa: F811 -- pytest injects the imported journey fixture.
from contextlib import closing
import json
import os
import sqlite3

import pytest

from remote_mng import updates as upd
from remote_mng.errors import RemoteError
from remote_mng.update_receipts import RECEIPT_LIMIT, compact_legacy_receipts, read_receipt
from test_updates import checked_record, journey  # noqa: F401


def reference(index):
    return {"id": f"{index:032x}", "target": "board-瀹為獙", "job_id": f"job-{index:032x}"}


def seed(home, count):
    with closing(sqlite3.connect(home / "state.sqlite3")) as db:
        db.execute("CREATE TABLE records (id TEXT PRIMARY KEY, kind TEXT, data TEXT)")
        db.executemany("INSERT INTO records VALUES (?, 'job_reference', ?)",
                       ((ref["id"], json.dumps(ref)) for ref in map(reference, range(count))))
        db.commit()


async def test_large_history_survives_update_status_rollback_and_explicit_recovery(journey, monkeypatch):
    home, root, claude, state = journey
    seed(home, 20_000)
    record = await checked_record(journey)
    await upd._execute(home, record)
    directory = upd._directory(home)
    path = directory / f"update-{record['id']}.json"
    assert path.stat().st_size < 32 * 1024
    assert record["backup"]["job_reference_count"] == record["retained_job_references"] == 20_000
    assert "job_references" not in record["backup"]
    assert (await upd.update_status(home, root, claude, record["id"]))["state"] == "succeeded"

    rollback = dict(record, id="c" * 32, plan=dict(record["plan"], action="rollback",
                    current_version="0.4.0", target_version="0.3.0"))
    await upd._execute(home, rollback)
    assert rollback["state"] == "rolled_back" and rollback["retained_job_references"] == 20_000

    # An earlier worker left a genuine legacy-sized failed receipt behind.
    original = dict(record, state="failed", backup={"database": record["backup"]["database"],
                    "job_references": list(map(reference, range(20_000)))})
    upd.dist._json(path, original)
    assert path.stat().st_size > RECEIPT_LIMIT
    summary = await upd.update_status(home, root, claude, record["id"])
    assert summary["state"] == "failed" and summary["backup"]["job_reference_count"] == 20_000
    assert path.stat().st_size > RECEIPT_LIMIT  # Status is read-only.
    assert (await upd.update_status(home, root, claude))["history"]

    def fake_start(args, home, update_id):
        p = directory / f"update-{update_id}.json"
        queued = read_receipt(p)
        # Signal monitor readiness without starting a second process.
        upd._progress(home, queued, "queued", pid=123, worker_started="synthetic")
        upd.dist._json(directory / f"monitor-{update_id}.json", {"url": "fixture", "pid": 123})
    monkeypatch.setattr(upd, "_spawn", fake_start)
    monkeypatch.setattr(upd, "_is_running", lambda pid: pid == 123)
    monkeypatch.setattr("remote_mng.update_ownership.process_stamp", lambda pid: "synthetic")
    recovery = await upd.recover_update(home, root, claude, record["id"])
    assert recovery["recovery_of"] == record["id"]
    async def no_monitor(*args):
        return None
    monkeypatch.setattr(upd, "_monitor", no_monitor)
    fixed = await upd.run_worker(home, recovery["id"], monitor_lifetime=0)
    assert fixed["state"] == "succeeded" and fixed["retained_job_references"] == 20_000
    # Older binaries read this small JSON too. Keep the original evidence byte-for-byte.
    assert path.stat().st_size < RECEIPT_LIMIT
    assert upd._read(path)["backup"]["legacy_receipt"] == "legacy-" + path.name
    assert json.loads((directory / ("legacy-" + path.name)).read_text(encoding="utf-8")) == original
    assert state["version"] == "0.3.0"

    # A new recovery takes a new snapshot. It must still catch loss since the
    # original failed update, and never call a program-only restore successful.
    with closing(sqlite3.connect(home / "state.sqlite3")) as db:
        db.execute("DELETE FROM records WHERE id=?", (reference(19_999)["id"],))
        db.commit()
    retry = await upd.recover_update(home, root, claude, record["id"])
    failed = await upd.run_worker(home, retry["id"], monitor_lifetime=0)
    assert failed["state"] == "failed" and failed["error"]["code"] == "update_verification_failed"
    assert failed["recovery"]["state"] == "needs_attention"
    assert (home / "runtime" / "update-switch.json").is_file()


@pytest.mark.parametrize("damage", ["removed", "retargeted", "job_id", "missing_backup", "moved_backup", "changed_backup"])
def test_snapshot_requires_every_original_identity_and_the_bound_backup(tmp_path, damage):
    seed(tmp_path, 20_000)
    work = tmp_path / "work"
    work.mkdir()
    snapshot = upd._database_snapshot(tmp_path, work)
    live, saved = tmp_path / "state.sqlite3", work / "state-before.sqlite3"
    with closing(sqlite3.connect(live)) as db:
        # Additional jobs are legitimate and do not hide changes to an existing ID.
        db.execute("INSERT INTO records VALUES (?, 'job_reference', ?)",
                   (reference(20_000)["id"], json.dumps(reference(20_000))))
        db.commit()
    upd._verify_references(tmp_path, work, snapshot)
    if damage == "missing_backup":
        saved.unlink()
    elif damage == "moved_backup":
        snapshot["database"] = str(saved.rename(tmp_path / "other.sqlite3"))
    elif damage == "changed_backup":
        with closing(sqlite3.connect(saved)) as db:
            db.execute("DELETE FROM records WHERE id=?", (reference(19_999)["id"],))
            db.commit()
    else:
        with closing(sqlite3.connect(live)) as db:
            ref = reference(19_999)
            if damage == "removed":
                db.execute("DELETE FROM records WHERE id=?", (ref["id"],))
            else:
                ref["target" if damage == "retargeted" else "job_id"] = "different"
                db.execute("UPDATE records SET data=? WHERE id=?", (json.dumps(ref), ref["id"]))
            db.commit()
    with pytest.raises(RemoteError, match="could not be verified") as exc:
        upd._verify_references(tmp_path, work, snapshot)
    assert exc.value.code == "update_verification_failed"
    live.unlink()
    if saved.exists():
        saved.unlink()


def test_bounded_legacy_reader_accepts_unicode_and_array_crossing_chunks(tmp_path):
    path = tmp_path / ("update-" + "e" * 32 + ".json")
    record = {"id": "e" * 32, "backup": {"job_references": [reference(i) for i in range(20_000)],
                                          "database": "original"}, "state": "succeeded"}
    path.write_text(json.dumps(record, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    summary = read_receipt(path)
    assert summary["backup"] == {"job_reference_count": 20_000, "database": "original"}
    archive = path.with_name("legacy-" + path.name)
    archive.write_text("a different receipt")
    with pytest.raises(RemoteError, match="differs"):
        compact_legacy_receipts(tmp_path)
    assert path.stat().st_size > RECEIPT_LIMIT


@pytest.mark.parametrize("contents", [
    {"unrelated": "x" * RECEIPT_LIMIT},
    {"other": {"job_references": [{"id": "test"}] * 200_000}},
    {"backup": {"job_references": [{"id": "a" * 66_000}] * 33}},
    {"backup": {"job_references": [{"id": "a"}] * 200_000}, "extra": "x" * RECEIPT_LIMIT},
])
def test_legacy_exception_only_applies_to_valid_bounded_reference_entries(tmp_path, contents):
    path = tmp_path / ("update-" + "a" * 32 + ".json")
    upd.dist._json(path, {"id": "a" * 32, **contents})
    with pytest.raises(RemoteError) as exc:
        read_receipt(path)
    assert exc.value.code == "invalid_update_record"


def test_unrelated_oversized_progress_keeps_previous_valid_receipt(tmp_path):
    upd._directory(tmp_path, create=True)
    record = {"id": "d" * 32, "plan": {"action": "rollback"}, "state": "queued", "pid": 0, "created_at": 0}
    upd._progress(tmp_path, record, "preparing")
    with pytest.raises(RemoteError) as exc:
        upd._progress(tmp_path, record, "verifying", diagnostic="眉" * RECEIPT_LIMIT)
    assert exc.value.code == "invalid_update_record"
    path = upd._directory(tmp_path) / f"update-{record['id']}.json"
    assert record["state"] == read_receipt(path)["state"] == "preparing"


@pytest.mark.skipif(os.name != "nt", reason="Native Windows sharing semantics")
@pytest.mark.parametrize("release_reader", [True, False])
def test_rollback_first_progress_with_active_receipt_reader(tmp_path, monkeypatch, release_reader):
    directory = upd._directory(tmp_path, create=True)
    record = {"id": "c" * 32, "plan": {"action": "rollback"}, "state": "queued", "events": []}
    path = directory / f"update-{record['id']}.json"
    upd.write_receipt(path, record)
    rename = os.replace
    conflicts = []
    with path.open("rb") as reader:
        def observed(source, target):
            try:
                return rename(source, target)
            except PermissionError as exc:
                conflicts.append((source, exc.winerror))
                if release_reader:
                    reader.close()
                raise

        monkeypatch.setattr(os, "replace", observed)
        if release_reader:
            upd._progress(tmp_path, record, "queued", pid=123)
        else:
            with pytest.raises(PermissionError) as exhausted:
                upd._progress(tmp_path, record, "queued", pid=123)
            assert exhausted.value.winerror in (5, 32)
    assert conflicts and all(code in (5, 32) for _, code in conflicts)
    assert len({source for source, _ in conflicts}) == 1
    assert read_receipt(path) == record
    assert len(record["events"]) == (1 if release_reader else 0)
    assert not list(directory.glob(".*.tmp"))

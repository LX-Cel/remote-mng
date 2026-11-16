import os
import time

from filelock import FileLock
import pytest

from remote_mng import updates
from remote_mng.update_ownership import process_stamp


@pytest.mark.parametrize("legacy", [False, True])
def test_reused_live_pid_cannot_own_an_old_update_or_its_monitor(tmp_path, legacy):
    directory = updates._directory(tmp_path, create=True)
    ident = "c" * 32
    record = {"id": ident, "state": "activating", "created_at": 1, "pid": os.getpid(),
              "plan": {"current_version": "0.14.1"}, "events": [{"state": "activating"}]}
    if not legacy:
        record.update(worker_started="previous-instance", worker_instance="first")
    updates.write_receipt(directory / f"update-{ident}.json", record)
    updates.dist._json(directory / f"monitor-{ident}.json", {"url": "stale", "pid": os.getpid()})
    actual = updates._record_status(tmp_path, ident)
    assert actual["state"] == "interrupted" and actual["can_recover"] and "monitor_url" not in actual
    if legacy:
        with FileLock(str(directory / "worker.lock")):
            # Another worker's global lock cannot make a younger process the
            # owner of a receipt which predates its creation.
            assert updates._record_status(tmp_path, ident)["state"] == "interrupted"
            record["updated_at"] = time.time()
            updates.write_receipt(directory / f"update-{ident}.json", record)
            assert updates._record_status(tmp_path, ident)["state"] == "activating"


def test_worker_endpoint_is_bound_to_process_and_instance_and_handoff_has_a_deadline(tmp_path):
    directory = updates._directory(tmp_path, create=True)
    ident = "a" * 32
    stamp = process_stamp(os.getpid())
    assert stamp and stamp == process_stamp(os.getpid())
    path = directory / f"update-{ident}.json"
    record = {"id": ident, "state": "verifying", "pid": os.getpid(), "created_at": time.time(),
              "worker_started": stamp, "worker_instance": "new"}
    updates.write_receipt(path, record)
    for instance, present in (("other", False), ("new", True)):
        updates.dist._json(directory / f"monitor-{ident}.json", {"pid": os.getpid(), "instance": instance, "url": "current"})
        actual = updates._record_status(tmp_path, ident)
        assert actual["state"] == "verifying" and ("monitor_url" in actual) == present
    record.update(state="handoff", pid=-1, updated_at=time.time())
    updates.write_receipt(path, record)
    assert updates._record_status(tmp_path, ident)["state"] == "handoff"
    record["updated_at"] -= 60
    updates.write_receipt(path, record)
    assert updates._record_status(tmp_path, ident)["state"] == "interrupted"

"""Bounded SFTP pipelines, final receipts, and readback before publication."""
# ruff: noqa: F811 -- pytest resolves imported fixtures by name.
import hashlib

import pytest

from remote_mng import transports
from remote_mng.core import Manager
from remote_mng.errors import RemoteError
from test_transports import ssh_target  # noqa: F401


async def test_multiblock_binary_round_trip_and_progress(ssh_target, tmp_path):
    cfg, remote = ssh_target
    original = bytes(range(256)) * 10000 + b"last fragment"
    sha256 = hashlib.sha256(original).hexdigest()
    source = tmp_path / "source"
    source.write_bytes(original)
    for direction, path in (("upload", source), ("download", tmp_path / "copy")):
        events = []
        result = await transports.transfer(cfg, str(path), "/payload", direction=direction, progress=events.append)
        assert result["sha256"] == sha256 and result["verification"] == "sha256"
        assert (remote / "payload").read_bytes() == path.read_bytes() == original
        assert sum(event["phase"] == "completed" for event in events) == 1
        assert events[-1]["completed_files"] == 1 and events[-1]["failed_files"] == 0
        assert events[-1]["verified_bytes"] == events[-1]["bytes_transferred"] == len(original)
        chunks = [event["bytes_transferred"] for event in events if event["phase"] == "transferring"]
        assert chunks[0] == 0 and chunks[-1] == len(original)
        assert 2 < len(chunks) < 10


@pytest.mark.parametrize("direction", ["upload", "download"])
async def test_readback_rejects_growth_past_last_complete_window(ssh_target, tmp_path, direction):
    cfg, remote = ssh_target
    path = tmp_path / "local"
    upload = direction == "upload"
    (path if upload else remote / "payload").write_bytes(b"z" * 1048576)

    def change_between_passes(event):
        if event["phase"] == "verifying" and not event["failed_files"]:
            changed = next(remote.glob("*.partial")) if upload else remote / "payload"
            with changed.open("ab") as stream:
                stream.write(b"changed")

    with pytest.raises(RemoteError) as error:
        await transports.transfer(cfg, str(path), "/payload", direction=direction, progress=change_between_passes)
    assert error.value.code == "verification_failed"
    assert not (remote / "payload" if upload else path).exists()
    assert not list(tmp_path.rglob("*.partial"))


async def test_parallel_manifest_progress_counts_skips_and_partial_failures(ssh_target, tmp_path):
    cfg, remote = ssh_target
    local = tmp_path / "source"
    local.mkdir()
    dest = remote / "dest"
    dest.mkdir()
    for name in ("same", "changed", "new"):
        (local / name).write_bytes(b"xyz")
    (dest / "same").write_bytes(b"xyz")
    (dest / "changed").write_bytes(b"old")
    events = []
    with pytest.raises(RemoteError) as error:
        await transports.transfer(cfg, str(local), "/dest", recursive=True, resume=True,
                                  concurrency=3, progress=events.append)
    assert error.value.code == "transfer_partial"
    assert (dest / "changed").read_bytes() == b"old"
    assert (dest / "new").read_bytes() == b"xyz"
    assert events[-1]["completed_files"] == 2 and events[-1]["failed_files"] == 1
    assert events[-1]["bytes_transferred"] == 3 and events[-1]["verified_bytes"] == 6
    assert all(a["completed_files"] <= b["completed_files"] for a, b in zip(events, events[1:]))


@pytest.mark.parametrize("failure", [True, False])
async def test_many_updates_coalesce_but_last_snapshot_survives(tmp_path, monkeypatch, failure):
    manager = Manager(tmp_path / "manager")
    snapshots = []
    update = manager.store.update

    def capture(operation_id, **fields):
        if "progress" in fields:
            snapshots.append(fields["progress"])
        return update(operation_id, **fields)

    async def send(*args, progress, **kwargs):
        for i in range(500):
            progress({"phase": "transferring", "total_files": 2, "bytes_transferred": i})
        if failure:
            raise RemoteError("verification_failed", "Changed while reading back")
        progress({"phase": "completed", "total_files": 2, "bytes_transferred": 500})
        return {"bytes": 500}

    monkeypatch.setattr(manager.store, "update", capture)
    monkeypatch.setattr(transports, "transfer", send)
    try:
        manager.config.put("board", {"host": "127.0.0.1", "port": 2222, "ssh_config": []})
        record = await manager.transfer_start("board", str(tmp_path / "source"), "/payload")
        final = await manager.operation_wait(record["id"])
        assert final["state"] == ("failed" if failure else "succeeded")
        assert final["progress"] == snapshots[-1]
        assert final["progress"]["bytes_transferred"] == (499 if failure else 500)
        assert 1 < len(snapshots) < 10
    finally:
        await manager.close()

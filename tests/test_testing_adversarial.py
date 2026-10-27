"""Adversarial interactive-test journeys: ownership, parser boundaries and evidence faults."""
import asyncio
import copy
import json

import pytest

from remote_mng.errors import RemoteError
from remote_mng.config import atomic_json
from remote_mng.core import Manager
from remote_mng.testing_evidence import Archive
from remote_mng.testing_simulator import CTPSimulator
from remote_mng.skill_install import _source_files, install_skill, MANIFEST_NAME
from test_testing_journeys import lab, submit, wait_for  # noqa: F401


async def started(manager, simulator, id):
    async with asyncio.timeout(5):
        while id not in simulator.starts or not (await manager.dispatch("test.get", {"id": id})).get("device_started"):
            await asyncio.sleep(0.01)
    return await manager.dispatch("test.get", {"id": id})


@pytest.fixture
async def restartable_lab(tmp_path):
    simulator = CTPSimulator(tmp_path / "simulator")
    await simulator.start()
    home = tmp_path / "home"
    home.mkdir()
    atomic_json(home / "config.json", simulator.document())
    manager = Manager(home)

    async def restart():
        nonlocal manager
        await manager.close()
        manager = Manager(home)
        return manager

    try:
        yield manager, simulator, restart
    finally:
        await manager.close()
        await simulator.close()


async def test_graceful_daemon_restart_can_reconcile_completed_device_run(restartable_lab):
    manager, simulator, restart = restartable_lab
    run = await submit(manager, "graceful-restart", duration=0.2)
    await started(manager, simulator, run["id"])
    manager = await restart()
    await asyncio.sleep(0.3)
    await manager.dispatch("test.reconcile", {"id": run["id"]})
    result = await wait_for(manager, run["id"], {"completed"}, timeout=2)
    assert result["verdict"] == "pass"
    assert not result["resource_held"]
    assert simulator.starts == [run["id"]]


async def test_cancel_ack_lost_before_restart_is_reconciled_without_resend(restartable_lab, monkeypatch):
    manager, simulator, restart = restartable_lab
    run = await submit(manager, "cancel-ack-restart", duration=3)
    await started(manager, simulator, run["id"])
    original_feed = manager.testing.feed

    def lose_cancel_ack(id, text, raw=None):
        if "CANCELLED" not in text:
            original_feed(id, text, raw)

    monkeypatch.setattr(manager.testing, "feed", lose_cancel_ack)
    await manager.dispatch("test.cancel", {"id": run["id"], "request_id": "cancel-once"})
    async with asyncio.timeout(2):
        while simulator.jobs[run["id"]]["state"] != "cancelled":
            await asyncio.sleep(0.01)
    manager = await restart()
    await manager.dispatch("test.reconcile", {"id": run["id"]})
    result = await wait_for(manager, run["id"], {"cancelled"}, timeout=2)
    assert result["verdict"] == "not_evaluated"
    assert not result["resource_held"]
    assert simulator.commands.count("CANCEL " + run["id"]) == 1


async def test_preexisting_unmanaged_alias_terminal_prevents_test_dispatch(lab):  # noqa: F811
    manager, simulator, _ = lab
    manager.config.put("alias", copy.deepcopy(manager.config.read()["targets"]["sim-ssh"]))
    configured = await manager.dispatch("test.config.get", {})
    cleared = await manager.dispatch("test.config.put", {
        "config": {"devices": {}, "definitions": {}},
        "expected_revision": configured["revision"], "dry_run": False})
    await manager.dispatch("session.open", {"target": "alias", "profile": "sim-ctp"})
    await manager.dispatch("test.config.put", {
        "config": configured["config"], "expected_revision": cleared["revision"], "dry_run": False})
    run = await submit(manager, "alias-conflict", duration=1)
    result = await wait_for(manager, run["id"])
    assert result["state"] == "needs_attention", result
    assert simulator.starts == [], "A TI must not share a device with an unowned alias frontend"


async def test_unmanaged_alias_cannot_open_a_managed_endpoint(lab):  # noqa: F811
    manager, simulator, _ = lab
    manager.config.put("alias", copy.deepcopy(manager.config.read()["targets"]["sim-ssh"]))
    with pytest.raises(RemoteError) as error:
        await manager.dispatch("session.open", {"target": "alias", "profile": "sim-ctp"})
    assert error.value.code == "test_managed_target"
    assert simulator.connections == 0


async def test_concurrent_reconcile_uses_one_replacement_frontend(lab):  # noqa: F811
    manager, simulator, _ = lab
    run = await submit(manager, "concurrent-reconcile", outcome="drop", duration=0.2)
    unknown = await wait_for(manager, run["id"])
    assert unknown["verdict"] == "unknown"
    await asyncio.sleep(0.3)
    before = simulator.connections
    results = await asyncio.gather(*[
        manager.dispatch("test.reconcile", {"id": run["id"]}) for _ in range(3)
    ], return_exceptions=True)
    assert any(not isinstance(result, Exception) for result in results)
    await wait_for(manager, run["id"], {"completed"})
    assert simulator.connections - before == 1, "Concurrent queries must not create competing readers for one run"
    assert simulator.starts == [run["id"]]


async def test_reconcile_does_not_reset_incomplete_terminal_control_string(lab):  # noqa: F811
    manager, simulator, _ = lab
    run = await submit(manager, "control-boundary", duration=3, outcome="silent")
    current = await started(manager, simulator, run["id"])
    sid = current["session_id"]
    # Feed through the real single-reader hook at an adversarial network boundary.
    manager.testing.feed(sid, "\x1b]0;")
    await manager.dispatch("test.reconcile", {"id": run["id"]})
    manager.testing.feed(sid, f"RESULT {run['id']} PASS errors=0 macro=0 lane=1\n")
    manager.testing.feed(sid, "\x07CTP> ")
    await asyncio.sleep(0.15)
    result = await manager.dispatch("test.get", {"id": run["id"]})
    assert result["verdict"] != "pass", "An OSC title payload cannot become PASS because a query reset the parser"
    assert result["resource_held"]


async def test_final_event_archive_failure_cannot_release_resources(lab, monkeypatch):  # noqa: F811
    manager, _, _ = lab
    original = Archive.append

    def fail_completed_event(self, stream, payload):
        if stream == "events":
            record = json.loads(payload)
            if record.get("event") == "state_changed" and record.get("state") == "completed":
                raise OSError("Injected full disk during final event persistence")
        return original(self, stream, payload)

    monkeypatch.setattr(Archive, "append", fail_completed_event)
    run = await submit(manager, "final-event-fault", duration=0.08)
    result = await wait_for(manager, run["id"])
    assert result["log_incomplete"]
    assert result["state"] == "needs_attention", result
    assert result["resource_held"], "Incomplete final evidence must not silently release the next test"


def test_missing_archive_segment_is_not_reported_as_contiguous_complete_evidence(tmp_path):
    archive = Archive(tmp_path, "a" * 32, 1024 * 1024, 1)
    archive.SEGMENT = 8
    archive.append("normalized", "first---second--third---\n")
    files = archive.segments("normalized")
    assert len(files) >= 3
    files[0].unlink()
    try:
        result = archive.read("normalized", 0, 100)
    except RemoteError as exc:
        assert exc.code in {"test_archive_gap", "test_archive_corrupt", "test_archive_incomplete"}
    else:
        assert result.get("gap") or result.get("log_incomplete"), result


async def test_duplicate_cancel_does_not_write_second_device_cancellation(lab):  # noqa: F811
    manager, simulator, _ = lab
    run = await submit(manager, "cancel-once", duration=3)
    await started(manager, simulator, run["id"])
    await asyncio.gather(*[
        manager.dispatch("test.cancel", {"id": run["id"], "request_id": "cancel-1"}) for _ in range(5)
    ])
    result = await wait_for(manager, run["id"], {"cancelled"})
    assert not result["resource_held"]
    assert simulator.commands.count(f"CANCEL {run['id']}") == 1


async def test_developer_handback_allows_next_run_without_losing_control_token(lab):  # noqa: F811
    manager, simulator, _ = lab
    first = await submit(manager, "before-handback")
    completed = await wait_for(manager, first["id"])
    assert completed["verdict"] == "pass"
    session_id = completed["session_id"]
    owned = await manager.session_claim(session_id, force=True, controller="developer:adversarial_test_page")
    await manager.session_release(session_id, owned["control_token"], resume=True)
    await manager.dispatch("test.resume", {"target": "sim-ssh"})
    second = await submit(manager, "after-handback")
    result = await wait_for(manager, second["id"])
    assert result["state"] == "completed" and result["verdict"] == "pass", result
    assert simulator.starts == [first["id"], second["id"]]


async def test_template_changes_are_refused_while_queue_is_paused(lab):  # noqa: F811
    manager, simulator, _ = lab
    await manager.dispatch("test.pause", {"target": "sim-ssh"})
    queued = await submit(manager, "paused-config")
    before = await manager.dispatch("test.config.get", {})
    config = copy.deepcopy(before["config"])
    config["definitions"]["sim-prbs"]["command"] = "DIFFERENT {run_id}"
    with pytest.raises(RemoteError, match="Pending|pending|Resolve|resolve"):
        await manager.dispatch("test.config.put", {"config": config, "expected_revision": before["revision"], "dry_run": False})
    assert (await manager.dispatch("test.get", {"id": queued["id"]}))["state"] == "queued"
    assert not simulator.starts


def test_new_skill_reference_is_packaged_and_manifest_protected(tmp_path):
    import hashlib
    payloads = _source_files()
    assert "references/testing.md" in payloads
    installed = install_skill(tmp_path / "isolated-claude")
    from pathlib import Path
    root = Path(installed["skill_dir"])
    manifest = json.loads((root / MANIFEST_NAME).read_text(encoding="utf-8"))
    assert manifest["files"]["references/testing.md"] == hashlib.sha256(payloads["references/testing.md"]).hexdigest()
    assert "test run" in (root / "references/testing.md").read_text(encoding="utf-8")

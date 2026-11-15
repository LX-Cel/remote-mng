"""Interactive tests exercise the shared manager and actual single-reader pump."""
import asyncio
import copy
import json
import sqlite3

import pytest

from remote_mng.config import atomic_json
from remote_mng.core import Manager, REQUEST_SOURCE
from remote_mng.errors import RemoteError
from remote_mng.testing_evidence import Archive, Normalizer, replay
from remote_mng.testing_models import validate_definition


def definition(**changes):
    return {"description": "simulator only", "allowed_targets": ["board", "alias"],
            "parameters": {"delay": {"type": "number", "minimum": 0, "maximum": 10, "default": 0.01},
                           "outcome": {"type": "string", "enum": ["PASS", "FAIL", "SILENT"], "default": "PASS"}},
            "command": "TI {run_id} {delay} {outcome}", "mode": "sync", "timeout_seconds": 5,
            "start_pattern": "BEGIN {run_id}", "success_pattern": r"RESULT {run_id} PASS errors=(?P<errors>\d+)",
            "failure_pattern": r"RESULT {run_id} FAIL errors=(?P<errors>\d+)",
            "query_command": "STATUS {run_id}", "cancel_command": "CANCEL {run_id}",
            "cancel_pattern": "CANCELLED {run_id}", "validation": "simulator", "enabled": True, **changes}


class SimTerminal:
    initial_output = "shell> "

    def __init__(self):
        self.queue = asyncio.Queue()
        self.writes = []
        self.jobs = {}
        self.tasks = []
        self.with_prompt = True

    async def read(self, n=4096):
        return await self.queue.get()

    async def write(self, data):
        self.writes.append(data)
        parts = data.strip().split()
        if parts == ["enter-ctp"]:
            self.queue.put_nowait("CTP> ")
        elif parts[0] == "TI":
            _, id, delay, outcome = parts
            self.jobs[id] = {"outcome": outcome, "cancelled": False}
            self.queue.put_nowait("\x1b[?2004h\x1b]0;hidden-title\x07BEGIN " + id + "\r\n")
            if outcome != "SILENT":
                async def finish():
                    await asyncio.sleep(float(delay))
                    if not self.jobs[id]["cancelled"]:
                        self.queue.put_nowait(f"RESULT {id} {outcome} errors={0 if outcome == 'PASS' else 3}\r\n" + ("CTP> " if self.with_prompt else ""))
                self.tasks.append(asyncio.create_task(finish()))
        elif parts[0] == "STATUS":
            self.queue.put_nowait(f"BEGIN {parts[1]}\r\nRESULT {parts[1]} PASS errors=0\r\nCTP> ")
        elif parts[0] == "CANCEL":
            self.jobs[parts[1]]["cancelled"] = True
            self.queue.put_nowait(f"CANCELLED {parts[1]}\r\nCTP> ")

    async def close(self):
        self.queue.put_nowait("")
        for task in self.tasks:
            task.cancel()


@pytest.fixture
async def lab(tmp_path, monkeypatch):
    manager = Manager(tmp_path)
    manager.config.put("board", {"host": "127.0.0.1", "port": 2222})
    manager.config.put("alias", {"host": "127.0.0.1", "port": 2222})
    config = manager.config.read()
    config["profiles"] = {"ctp": {"enter": "enter-ctp", "prompt": r"CTP> $", "timeout": 5}}
    atomic_json(manager.config.path, config)
    value = {"devices": {target: {"profile": "ctp", "resources": ["shared-board"]} for target in ["board", "alias"]},
             "definitions": {"smoke": definition()}, "settings": {"min_free_bytes": 1}}
    current = manager.testing.config_get()
    manager.testing.configure(value, current["revision"], dry_run=False)
    terminals = []
    async def connect(*args, **kwargs):
        terminal = SimTerminal()
        terminals.append(terminal)
        return terminal
    monkeypatch.setattr("remote_mng.transports.open_terminal", connect)
    yield manager, terminals
    await manager.close()


async def wait_for_run(manager, id, field, expected, timeout):
    # The worker persists its result independently. A delayed observer may wake
    # after the deadline with the expected result already available.
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        run = manager.testing.get(id)
        if run.get(field) in expected:
            return run
        remaining = deadline - loop.time()
        if remaining <= 0:
            pytest.fail(f"Waiting for {field} in {expected}, last observed: {run!r}")
        await asyncio.sleep(min(0.02, remaining))


async def wait_state(manager, id, states, timeout=15):
    return await wait_for_run(manager, id, "state", states, timeout)


async def wait_phase(manager, id, phase):
    return await wait_for_run(manager, id, "phase", {phase}, 15)


async def test_serial_runs_reuse_session_and_produce_verified_evidence(lab):
    manager, terminals = lab
    first = await manager.dispatch("test.run", {"target": "board", "test": "smoke", "parameters": {"delay": .03}, "request_id": "first"})
    second = manager.testing.submit("board", "smoke", {"outcome": "FAIL"}, "second")
    a = await wait_state(manager, first["id"], {"completed"})
    b = await wait_state(manager, second["id"], {"completed"})
    assert a["verdict"] == "pass" and b["verdict"] == "fail"
    assert a["metrics"]["errors"]["value"] == 0 and b["metrics"]["errors"]["value"] == 3
    assert len(terminals) == 1 and a["session_id"] == b["session_id"]
    assert not a["resource_held"] and len(a["evidence"]) == 2
    logs = manager.testing.logs(a["id"])
    assert "BEGIN" in logs["data"] and "hidden-title" not in logs["data"] and "\x1b" not in logs["data"]
    report = manager.testing.report(b["id"], "junit")
    assert '<failure' in report["content"]


async def test_duplicate_submission_and_conflict(lab):
    manager, terminals = lab
    with pytest.raises(RemoteError) as missing:
        manager.testing.get_request("board", "repeat")
    assert missing.value.code == "not_found"
    assert manager.testing.list()["runs"] == [] and not terminals
    one = manager.testing.submit("board", "smoke", {}, "repeat")
    with pytest.raises(RemoteError) as wrong_target:
        manager.testing.get_request("alias", "repeat")
    assert wrong_target.value.code == "not_found"
    for _ in range(2):
        assert manager.testing.get_request("board", "repeat")["id"] == one["id"]
    assert len(manager.testing.list()["runs"]) == 1
    two = manager.testing.submit("board", "smoke", {}, "repeat")
    assert one["id"] == two["id"]
    with pytest.raises(RemoteError, match="different"):
        manager.testing.submit("board", "smoke", {"outcome": "FAIL"}, "repeat")
    await wait_state(manager, one["id"], {"completed"})
    assert sum(line.startswith("TI ") for line in terminals[0].writes) == 1


async def test_wait_state_checks_final_observation_at_deadline(lab):
    manager, _ = lab
    job = manager.testing.submit("board", "smoke", {}, "deadline")
    await wait_state(manager, job["id"], {"completed"})
    # A delayed observer can resume exactly at the deadline with the result already persisted.
    final = await wait_state(manager, job["id"], {"completed"}, timeout=0)
    assert final["verdict"] == "pass"
    with pytest.raises(pytest.fail.Exception, match="completed"):
        await wait_state(manager, job["id"], {"cancelled"}, timeout=0)


async def test_unknown_holds_resource_blocks_alias_and_reconcile_is_read_only(lab):
    manager, terminals = lab
    conf = manager.testing.config_get()
    conf["config"]["definitions"]["smoke"]["timeout_seconds"] = .04
    manager.testing.configure(conf["config"], conf["revision"], False)
    one = manager.testing.submit("board", "smoke", {"outcome": "SILENT"}, "one")
    two = manager.testing.submit("alias", "smoke", {}, "two")
    unknown = await wait_state(manager, one["id"], {"needs_attention"})
    assert unknown["reason"] == "test_timeout" and unknown["resource_held"]
    assert manager.testing.get(two["id"])["state"] == "queued"
    await manager.testing.reconcile(one["id"])
    assert (await wait_state(manager, one["id"], {"completed"}))["verdict"] == "pass"
    assert sum(line.startswith("TI ") for line in terminals[0].writes) == 1
    assert any(line.startswith("STATUS ") for line in terminals[0].writes)


async def test_caller_cancellation_does_not_stop_daemon_owned_test(lab):
    manager, _ = lab
    result = manager.testing.submit("board", "smoke", {"delay": .08}, "background")
    await wait_phase(manager, result["id"], "observing")
    observer = asyncio.create_task(asyncio.sleep(30))
    observer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await observer
    assert (await wait_state(manager, result["id"], {"completed"}))["verdict"] == "pass"


async def test_cancel_queued_and_wait_for_device_cancel_ack(lab):
    manager, terminals = lab
    manager.testing.pause("board")
    pending = manager.testing.submit("board", "smoke", {}, "queued")
    cancelled = await manager.testing.cancel(pending["id"], "cancel-q")
    assert cancelled["state"] == "cancelled" and not terminals
    manager.testing.resume("board")
    running = manager.testing.submit("board", "smoke", {"delay": .8}, "running")
    await wait_phase(manager, running["id"], "observing")
    await manager.testing.cancel(running["id"], "cancel-running")
    result = await wait_state(manager, running["id"], {"cancelled"})
    assert result["verdict"] == "not_evaluated" and not result["resource_held"]
    await manager.testing.cancel(running["id"], "cancel-running")
    assert sum(line.startswith("CANCEL ") for line in terminals[0].writes) == 1


async def test_run_actions_reject_a_stale_confirmed_state_before_device_input(lab):
    manager, terminals = lab
    manager.testing.pause("board")
    queued = manager.testing.submit("board", "smoke", {"outcome": "SILENT"}, "stale-confirmation")
    manager.testing.resume("board")
    await wait_phase(manager, queued["id"], "observing")
    for method, params in [
        ("test.cancel", {"request_id": "old-queue-confirmation"}),
        ("test.reconcile", {}),
        ("test.resolve", {"note": "old confirmation", "confirm": True}),
        ("test.cleanup", {"dry_run": False, "expected_plan": "old-plan"}),
    ]:
        with pytest.raises(RemoteError) as error:
            await manager.dispatch(method, {"id": queued["id"], "expected_state": "queued", **params})
        assert error.value.code == "test_state_changed"
        assert error.value.details == {"id": queued["id"], "state": "running"}
    writes = terminals[0].writes
    assert not any(line.startswith(("CANCEL ", "STATUS ")) for line in writes)
    assert manager.testing.get(queued["id"])["resource_held"]
    await manager.testing.cancel(queued["id"], "fresh-confirmation", expected_state="running")
    assert (await wait_state(manager, queued["id"], {"cancelled"}))["state"] == "cancelled"
    assert sum(line.startswith("CANCEL ") for line in writes) == 1


async def test_disconnect_keeps_unknown_and_prevents_new_operation(lab):
    manager, terminals = lab
    result = manager.testing.submit("board", "smoke", {"outcome": "SILENT"}, "disconnect")
    await wait_phase(manager, result["id"], "observing")
    await terminals[0].close()
    unknown = await wait_state(manager, result["id"], {"needs_attention"})
    assert unknown["verdict"] == "unknown" and unknown["resource_held"]
    with pytest.raises(RemoteError) as exc:
        await manager.exec_start("alias", "echo should-not-run")
    assert exc.value.code == "test_resource_busy"


async def test_restart_preserves_history_claims_and_does_not_replay(lab):
    manager, terminals = lab
    result = manager.testing.submit("board", "smoke", {"outcome": "SILENT"}, "restart")
    await wait_phase(manager, result["id"], "observing")
    # Simulate a manager lifetime ending while leaving its SQLite and archive intact.
    await manager.testing.close()
    replacement = type(manager.testing)(manager)
    run = replacement.get(result["id"])
    assert run["state"] == "needs_attention" and run["resource_held"]
    assert replacement.get_request("board", "restart") == run
    assert replacement.submit("board", "smoke", {"outcome": "SILENT"}, "restart")["id"] == result["id"]
    assert sum(line.startswith("TI ") for line in terminals[0].writes) == 1
    assert "BEGIN" in replacement.logs(result["id"])["data"]
    await replacement.close()


async def test_control_policy_and_handoff_are_not_implicit_test_completion(lab):
    manager, _ = lab
    with pytest.raises(RemoteError) as exc:
        await manager.session_open("board")
    assert exc.value.code == "test_managed_target"
    result = manager.testing.submit("board", "smoke", {"outcome": "SILENT"}, "handoff")
    live = await wait_phase(manager, result["id"], "observing")
    session = manager.sessions[live["session_id"]]
    with pytest.raises(RemoteError):
        await manager.session_write(session.id, "arbitrary", session.token)
    manager.testing.handoff(session.id)
    run = manager.testing.get(result["id"])
    assert run["state"] == "needs_attention" and run["control"]["paused"]
    with pytest.raises(RemoteError):
        manager.testing.resume("board")
    done = manager.testing.resolve(result["id"], "Device verified idle manually", True)
    assert done["verdict"] == "unknown" and not done["resource_held"]


async def test_storage_quota_marks_evidence_incomplete_and_holds_resource(lab):
    manager, terminals = lab
    conf = manager.testing.config_get()
    conf["config"]["settings"]["archive_max_bytes"] = 1800
    manager.testing.configure(conf["config"], conf["revision"], False)
    result = manager.testing.submit("board", "smoke", {"outcome": "SILENT"}, "quota")
    await wait_phase(manager, result["id"], "observing")
    terminals[0].queue.put_nowait("x" * 3000 + "\n")
    unknown = await wait_state(manager, result["id"], {"needs_attention"})
    assert unknown["log_incomplete"] and unknown["resource_held"] and unknown["verdict"] == "unknown"


async def test_raw_evidence_access_is_explicit_and_default_is_normalized(lab):
    manager, _ = lab
    run = manager.testing.submit("board", "smoke", {}, "raw")
    await wait_state(manager, run["id"], {"completed"})
    with pytest.raises(RemoteError) as exc:
        manager.testing.logs(run["id"], "raw")
    assert exc.value.code == "raw_access_denied"
    token = REQUEST_SOURCE.set("developer_console")
    try:
        raw = manager.testing.logs(run["id"], "raw")
        assert raw["data_base64"] and raw["data"] == ""
        assert raw["raw_capture"]["source"] == "redacted_utf8_transcript"
    finally:
        REQUEST_SOURCE.reset(token)


async def test_simulator_rules_cannot_target_non_loopback_and_high_risk_rejected(lab):
    manager, _ = lab
    manager.config.put("board", {"host": "192.0.2.1"})
    preview = manager.testing.preflight("board", "smoke", {})
    assert "simulator_requires_loopback" in preview["blockers"]
    with pytest.raises(RemoteError):
        manager.testing.submit("board", "smoke", {}, "unsafe")
    conf = manager.testing.config_get()
    conf["config"]["definitions"]["smoke"]["risk"] = "high"
    manager.testing.configure(conf["config"], conf["revision"], False)
    assert "high_risk_not_supported" in manager.testing.preflight("alias", "smoke", {})["blockers"]


async def test_configuration_preview_and_active_guard(lab):
    manager, _ = lab
    conf = manager.testing.config_get()
    draft = copy.deepcopy(conf["config"])
    draft["definitions"]["smoke"]["description"] = "preview"
    preview = manager.testing.configure(draft, conf["revision"])
    assert preview["changed"] and preview["dry_run"]
    assert manager.testing.config_get()["config"]["definitions"]["smoke"]["description"] != "preview"
    manager.testing.pause("board")
    manager.testing.submit("board", "smoke", {}, "pending")
    with pytest.raises(RemoteError) as exc:
        manager.testing.configure(draft, conf["revision"], False)
    assert exc.value.code == "test_configuration_busy"


async def test_idle_managed_endpoint_cannot_be_bypassed_through_unmanaged_alias(lab):
    manager, _ = lab
    manager.config.put("unmanaged-alias", {"host": "127.0.0.1", "port": 2222})
    with pytest.raises(RemoteError) as exc:
        await manager.exec_start("unmanaged-alias", "TI unrestricted")
    assert exc.value.code == "test_managed_target"
    with pytest.raises(RemoteError):
        await manager.session_open("unmanaged-alias")
    manager.config.put("unrelated", {"host": "127.0.0.1", "port": 2223})
    manager.testing.guard_target("unrelated", "exec.start")


async def test_async_runs_query_without_replaying_the_test(lab):
    manager, terminals = lab
    conf = manager.testing.config_get()
    conf["config"]["definitions"]["smoke"].update(mode="async", poll_interval_seconds=.05)
    manager.testing.configure(conf["config"], conf["revision"], False)
    submitted = manager.testing.submit("board", "smoke", {"outcome": "SILENT"}, "query-only")
    done = await wait_state(manager, submitted["id"], {"completed"})
    assert done["verdict"] == "pass"
    assert sum(line.startswith("TI ") for line in terminals[0].writes) == 1
    assert any(line.startswith("STATUS ") for line in terminals[0].writes)


async def test_cleanup_preserves_deduplication_and_results(lab):
    manager, terminals = lab
    submitted = manager.testing.submit("board", "smoke", {}, "archive-cleanup")
    await wait_state(manager, submitted["id"], {"completed"})
    preview = manager.testing.cleanup(submitted["id"])
    assert preview["files"] and preview["bytes"] > 0
    with pytest.raises(RemoteError):
        manager.testing.cleanup(submitted["id"], False, "stale-plan")
    manager.testing.cleanup(submitted["id"], False, preview["plan"])
    with pytest.raises(RemoteError) as exc:
        manager.testing.logs(submitted["id"])
    assert exc.value.code == "test_evidence_removed"
    repeated = manager.testing.submit("board", "smoke", {}, "archive-cleanup")
    assert repeated["id"] == submitted["id"] and repeated["verdict"] == "pass"
    assert sum(line.startswith("TI ") for line in terminals[0].writes) == 1
    assert manager.testing.report(submitted["id"])["report"]["archive"]


async def test_changed_preview_revision_cannot_submit_new_test(lab):
    manager, terminals = lab
    preview = manager.testing.preflight("board", "smoke", {})
    conf = manager.testing.config_get()
    conf["config"]["definitions"]["smoke"]["description"] = "changed"
    manager.testing.configure(conf["config"], conf["revision"], False)
    with pytest.raises(RemoteError) as exc:
        manager.testing.submit("board", "smoke", {}, "stale-preview", preview["revision"])
    assert exc.value.code == "config_conflict" and not terminals


async def test_impossible_archive_budget_never_sends_a_test(lab):
    manager, terminals = lab
    conf = manager.testing.config_get()
    conf["config"]["settings"]["archive_max_bytes"] = 1
    manager.testing.configure(conf["config"], conf["revision"], False)
    result = manager.testing.submit("board", "smoke", {}, "no-storage")
    await asyncio.sleep(.02)
    current = manager.testing.get(result["id"])
    assert current["state"] == "needs_attention" and current["log_incomplete"]
    assert not terminals


@pytest.mark.parametrize("saved_flag", [False, True])
async def test_restart_between_local_claim_and_dispatch_can_resume_unsent_queue(lab, saved_flag):
    manager, terminals = lab
    manager.testing.pause("board")
    result = manager.testing.submit("board", "smoke", {}, "claimed-not-dispatched")
    record = manager.testing._get(result["id"])
    record["resource_held"] = saved_flag
    with manager.testing.db:
        manager.testing.db.executemany("INSERT INTO testing_claims VALUES (?,?)",
                                       [(key, record["id"]) for key in record["resources"]])
        manager.testing.db.execute("UPDATE testing_runs SET data=? WHERE id=?", (json.dumps(record), record["id"]))
    await manager.testing.close()
    replacement = type(manager.testing)(manager)
    manager.testing = replacement
    assert not replacement.get(result["id"])["resource_held"]
    replacement.resume("board")
    done = await wait_state(manager, result["id"], {"completed"})
    assert done["verdict"] == "pass"
    assert sum(line.startswith("TI ") for line in terminals[0].writes) == 1


async def test_failed_run_update_rolls_back_claim_and_release(lab):
    manager, terminals = lab
    engine = manager.testing
    engine.pause("board")
    run = engine._get(engine.submit("board", "smoke", {}, "atomic")["id"])

    def fail_write():
        engine.db.execute("""CREATE TEMP TRIGGER fail_projection BEFORE INSERT ON records
                             WHEN NEW.kind='test_run' BEGIN SELECT RAISE(ABORT,'projection fault'); END""")

    fail_write()
    with pytest.raises(sqlite3.IntegrityError, match="projection fault"):
        engine._start(run)
    assert engine._conflicts(run["resources"]) == []
    assert engine.get(run["id"])["state"] == manager.store.get(run["id"])["state"] == "queued"
    engine.db.execute("DROP TRIGGER fail_projection")
    run = engine._get(run["id"])
    assert engine._start(run)
    engine._change(run, "needs_attention", "connection_lost", verdict="unknown")
    fail_write()
    with pytest.raises(sqlite3.IntegrityError, match="projection fault"):
        engine.resolve(run["id"], "operator checked the board", confirm=True)
    assert engine.get(run["id"])["state"] == manager.store.get(run["id"])["state"] == "needs_attention"
    assert engine._conflicts(run["resources"]) == [run["id"]]
    assert not terminals


async def test_manual_resolution_commits_pause_with_release_and_requires_resume_after_restart(lab):
    manager, terminals = lab
    engine = manager.testing
    run = engine._get(engine.submit("board", "smoke", {}, "resolve-pause")["id"])
    assert engine._start(run)
    engine._change(run, "needs_attention", "connection_lost", verdict="unknown")
    prior_run = engine._get(run["id"])
    prior_record = manager.store.get(run["id"])
    def events():
        return engine.db.execute("SELECT data FROM testing_events WHERE run_id=? ORDER BY seq", (run["id"],)).fetchall()
    prior_events = events()
    engine.db.execute("""CREATE TEMP TRIGGER refuse_pause BEFORE INSERT ON testing_controls
                         BEGIN SELECT RAISE(ABORT, 'pause fault'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="pause fault"):
        engine.resolve(run["id"], "operator verified idle", confirm=True)
    assert engine._get(run["id"]) == prior_run and manager.store.get(run["id"]) == prior_record
    assert engine._conflicts(run["resources"]) == [run["id"]]
    assert events() == prior_events
    assert engine._control("board") == {"paused": False, "reason": None}

    engine.db.execute("DROP TRIGGER refuse_pause")
    resolved = engine.resolve(run["id"], "operator verified idle", confirm=True)
    assert resolved["state"] == "completed" and resolved["verdict"] == "unknown"
    assert len(events()) == len(prior_events) + 1
    await engine.close()
    engine = manager.testing = type(engine)(manager)
    assert engine.get(run["id"])["control"] == {"paused": True, "reason": "resolution_requires_resume"}
    assert not engine._conflicts(run["resources"])
    queued = engine.submit("board", "smoke", {}, "after-resolution")
    await engine.scheduler
    assert engine.get(queued["id"])["state"] == "queued" and not terminals
    engine.resume("board")
    assert (await wait_state(manager, queued["id"], {"completed"}))["verdict"] == "pass"
    assert sum(line.startswith("TI ") for terminal in terminals for line in terminal.writes) == 1


async def test_restart_repairs_only_missing_or_stale_history_using_the_original_device(lab):
    manager, terminals = lab
    engine = manager.testing
    engine.pause("board")
    original_generation = manager.lifecycle.current("board")
    pending = {}
    for name in ("missing", "cancelled", "healthy"):
        accepted = engine.submit("board", "smoke", {}, name)
        pending[name] = engine._get(accepted["id"])
        await engine.cancel(accepted["id"], "cancel-" + name)
    await engine.close()
    manager.config.put("board", {"host": "127.0.0.2", "port": 2222})
    new_generation = manager.lifecycle.current("board")
    assert new_generation != original_generation
    queued, cancelled, healthy = (pending[name] for name in ("missing", "cancelled", "healthy"))
    stale = manager.store.get(cancelled["id"])
    stale.update(state="queued", status="queued", reason=None, target_generation=new_generation)
    with engine.db:
        engine.db.execute("UPDATE testing_runs SET data=? WHERE id=?", (json.dumps(queued), queued["id"]))
        engine.db.execute("DELETE FROM records WHERE id=?", (queued["id"],))
        engine.db.execute("UPDATE records SET data=? WHERE id=?", (json.dumps(stale), cancelled["id"]))
    stable_history = manager.store.get(healthy["id"])
    for _ in range(2):
        engine = manager.testing = type(engine)(manager)
        for run, expected_state in ((queued, "queued"), (cancelled, "cancelled")):
            history = manager.store.get(run["id"])
            assert history["state"] == history["status"] == expected_state
            assert history["target_generation"] == original_generation
            assert history["created_at"] == run["created_at"]
            assert history["reason"] == engine.get(run["id"]).get("reason")
        assert manager.store.get(healthy["id"]) == stable_history
        await engine.close()
    assert not terminals


@pytest.mark.parametrize("resolved_first", [0, 1])
async def test_restart_repairs_missing_claims_without_displacing_another_uncertain_run(lab, resolved_first):
    manager, terminals = lab
    engine = manager.testing
    engine.pause("board")
    engine.pause("alias")
    one = engine._get(engine.submit("board", "smoke", {}, "uncertain")["id"])
    two = engine._get(engine.submit("alias", "smoke", {}, "owner")["id"])
    done = engine._get(engine.submit("board", "smoke", {}, "finished")["id"])
    await engine.close()
    with engine.db:
        # Even a queued row must not be replayed if send intent survived.
        one.update(sent_at=1, resource_held=False)
        two.update(state="needs_attention", resource_held=True, sent_at=2, verdict="unknown")
        done.update(state="completed", verdict="pass", resource_held=True)
        for run in (one, two, done):
            engine.db.execute("UPDATE testing_runs SET data=? WHERE id=?", (json.dumps(run), run["id"]))
        engine.db.executemany("INSERT INTO testing_claims VALUES (?,?)", [(key, two["id"]) for key in two["resources"]])
        engine.db.execute("INSERT INTO testing_claims VALUES (?,?)", ("target:board", done["id"]))
    engine = manager.testing = type(engine)(manager)
    assert engine.get(done["id"])["verdict"] == "pass"
    assert not engine.get(done["id"])["resource_held"]
    assert engine.get(one["id"])["state"] == engine.get(two["id"])["state"] == "needs_attention"
    assert engine.get(one["id"])["resource_held"] and engine.get(two["id"])["resource_held"]
    assert set(engine._conflicts(["resource:shared-board"])) == {one["id"], two["id"]}
    first, remaining = (one, two) if resolved_first == 0 else (two, one)
    engine.resolve(first["id"], "operator checked test", confirm=True)
    assert engine._conflicts(["resource:shared-board"]) == [remaining["id"]]
    await engine.close()
    engine = manager.testing = type(engine)(manager)
    with pytest.raises(RemoteError, match="unknown test"):
        engine.resume("board")
    engine.resolve(remaining["id"], "checked second test", confirm=True)
    assert not engine._conflicts(one["resources"] + two["resources"])
    assert engine.get(first["id"])["verdict"] == engine.get(remaining["id"])["verdict"] == "unknown"
    assert not terminals


async def test_legacy_cancel_with_incomplete_evidence_stays_blocked_until_manual_resolution(lab, monkeypatch):
    manager, terminals = lab
    engine = manager.testing
    engine.pause("board")
    run = engine._get(engine.submit("board", "smoke", {}, "cancel-unknown")["id"])
    await engine.close()
    run.update(state="cancelled", sent_at=1, cancel_request="cancel-once", log_incomplete=True, resource_held=True)
    with engine.db:
        engine.db.execute("UPDATE testing_runs SET data=? WHERE id=?", (json.dumps(run), run["id"]))
    engine = manager.testing = type(engine)(manager)
    assert engine.get(run["id"])["state"] == "needs_attention"
    assert engine._conflicts(run["resources"]) == [run["id"]]
    def disk_full(*args):
        raise OSError("out of space")
    monkeypatch.setattr(Archive, "append", disk_full)
    resolved = engine.resolve(run["id"], "operator verified idle", confirm=True)
    assert (resolved["state"], resolved["verdict"], resolved["log_incomplete"]) == ("completed", "unknown", True)
    assert not engine._conflicts(run["resources"])
    assert engine.get(run["id"])["resolution_note"] == "operator verified idle"
    assert not terminals


def test_replay_requires_this_run_start_and_final_line_and_extracts_metrics():
    rule = validate_definition(definition())
    text = "RESULT replay PASS errors=999\nTI echo RESULT replay PASS errors=99\n"
    text += "\x1b]0;RESULT replay PASS errors=44\x07BEGIN replay\nRESULT replay PASS errors=0\n"
    result = replay(rule, text)
    assert result["verdict"] == "pass" and result["metrics"]["errors"]["value"] == 0
    assert len(result["evidence"]) == 2
    assert replay(rule, "BEGIN replay\nRESULT replay PASS errors=0")["verdict"] == "unknown"
    for cut in range(len(text) + 1):
        normal = Normalizer()
        assert normal.feed(text[:cut]) + normal.feed(text[cut:]) == Normalizer().feed(text)


def test_async_rules_require_correlation_and_conflicting_results_are_unknown():
    with pytest.raises(RemoteError):
        validate_definition(definition(mode="async", start_pattern="BEGIN", success_pattern="PASS", failure_pattern="FAIL"))
    rule = validate_definition(definition(success_pattern="RESULT replay PASS errors=0", failure_pattern="RESULT replay PASS errors=0"))
    with pytest.raises(RemoteError) as exc:
        replay(rule, "BEGIN replay\nRESULT replay PASS errors=0\n")
    assert exc.value.code == "test_ambiguous_result"


def test_archive_segments_preserve_unicode_and_complete_bytes(tmp_path):
    archive = Archive(tmp_path, "a" * 32, 100000, 1)
    archive.SEGMENT = 7
    text = "中文😀" * 30
    archive.append("normalized", text)
    assert len(archive.segments("normalized")) > 1
    cursor, result = 0, ""
    while cursor < archive.size("normalized"):
        page = archive.read("normalized", cursor, 1)
        assert page["next_offset"] > cursor
        cursor = page["next_offset"]
        result += page["data"]
    assert result == text
    assert all(len(item["sha256"]) == 64 for item in archive.manifest())

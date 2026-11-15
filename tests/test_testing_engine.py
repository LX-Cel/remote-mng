"""Interactive tests exercise the shared manager and actual single-reader pump."""
import asyncio
import copy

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
    one = manager.testing.submit("board", "smoke", {}, "repeat")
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


async def test_restart_between_local_claim_and_dispatch_can_resume_unsent_queue(lab):
    manager, terminals = lab
    manager.testing.pause("board")
    result = manager.testing.submit("board", "smoke", {}, "claimed-not-dispatched")
    record = manager.testing._get(result["id"])
    assert manager.testing._claims(record)
    await manager.testing.close()
    replacement = type(manager.testing)(manager)
    manager.testing = replacement
    assert not replacement.get(result["id"])["resource_held"]
    replacement.resume("board")
    done = await wait_state(manager, result["id"], {"completed"})
    assert done["verdict"] == "pass"
    assert sum(line.startswith("TI ") for line in terminals[0].writes) == 1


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

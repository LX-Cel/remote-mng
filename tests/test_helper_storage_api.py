"""Reviewed Helper storage changes are explicit, bound, and preserve history."""
import asyncio
import copy
import time

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from remote_mng.core import Manager
from remote_mng.dashboard import install_dashboard
from remote_mng.errors import RemoteError
from remote_mng.jobs import JobClient


OLD = "~/.local/share/remote-mng"
SELECTED = "/tmp/remote-mng-0-fixture"


@pytest.fixture
async def recovery(tmp_path, monkeypatch):
    manager = Manager(tmp_path / "isolated-manager")
    manager.config.put("board", {"protocol": "telnet", "host": "127.0.0.1", "shell": "auto",
        "transfer": {"host": "127.0.0.1", "port": 9, "username": "Administrator"}})
    state = {"installs": [], "health": [], "probes": [], "remote_jobs": False, "existing_helper": False,
             "missing_home": False, "execution": {"protocol": "telnet", "configured_username": None,
                  "username": "root", "uid": 0, "home": "/root"}, "expected_install": [], "history_unknown": False}

    async def storage(client, paths=None):
        state["probes"].append({"config": copy.deepcopy(client.target), "paths": paths})
        if state.get("pause_recheck") and paths and not state.get("recheck_paused"):
            state["recheck_paused"] = True
            state["recheck_started"].set()
            await state["pause_recheck"].wait()
        candidates = [
            {"path": OLD, "resolved_path": "/root/.local/share/remote-mng", "writable": False,
             "persistence": "unknown", "reason": "read_only_filesystem",
             "existing_helper": state["existing_helper"], "existing_jobs": state["remote_jobs"],
             "history_status": "unknown" if state["history_unknown"] else "present" if state["remote_jobs"] else "absent"},
            {"path": SELECTED, "resolved_path": SELECTED, "writable": True,
             "persistence": "volatile", "reason": "writable", "existing_helper": False, "existing_jobs": False,
             "history_status": "absent"},
        ]
        if state["missing_home"]:
            candidates[0].update(resolved_path=None, writable=False, reason="home_unavailable")
        if client.helper_dir == SELECTED:
            candidates = [{**candidates[1], "existing_helper": bool(state["installs"])}, candidates[0]]
        if paths:
            candidates = [candidate for candidate in candidates if candidate["path"] in paths or candidate["resolved_path"] in paths]
        identity = {**state["execution"], **({"home": None} if state["missing_home"] else {})}
        if len(state["probes"]) > 1:
            identity.update(state.get("identity_changes_after_first", {}))
        return {"execution": identity,
                "configured_directory": client.helper_dir, "candidates": candidates, "checked_at": time.time()}

    async def install(client, expected_execution=None, expected_directory=None):
        state["installs"].append(copy.deepcopy(client.target))
        state["expected_install"].append({"execution": expected_execution, "directory": expected_directory})
        if state.get("install_error"):
            raise RemoteError("helper_directory_unwritable", "Fixture write failed")
        return {"installed": True, "verified": True, "helper_dir": client.helper_dir,
                "resolved_helper_dir": client.helper_dir, "helper_path": client.helper_dir + "/job-helper-v1.sh"}

    async def health(client):
        state["health"].append(copy.deepcopy(client.target))
        return {"protocol": 1, "space_ready": True, "free_bytes": 1024 * 1024 * 100,
                "used_bytes": 0, "helper_dir": client.helper_dir, "resolved_helper_dir": client.helper_dir}

    monkeypatch.setattr(JobClient, "storage", storage, raising=False)
    monkeypatch.setattr(JobClient, "install", install)
    monkeypatch.setattr(JobClient, "health", health)
    try:
        yield manager, state
    finally:
        if not manager.closing:
            await manager.close()


def arguments(plan, **changes):
    return {"target": "board", "plan_id": plan["plan_id"], "path": SELECTED,
            "expected_revision": plan["revision"], "expected_target_generation": plan["target_generation"],
            "confirmed": True, **changes}


async def test_storage_preview_does_not_save_config_or_install_and_apply_uses_telnet(recovery):
    manager, state = recovery
    before = copy.deepcopy(manager.config.read())
    plan = await manager.job_storage("board")
    assert manager.config.read() == before
    assert plan["relocation"]["allowed"] is True
    assert plan["plan_id"] and plan["expires_at"] > time.time()
    assert state["installs"] == []
    await manager.job_storage_install(**arguments(plan))
    after = manager.config.read()["targets"]["board"]
    assert after["helper_dir"] == SELECTED
    assert after["transfer"] == before["targets"]["board"]["transfer"]
    assert len(state["installs"]) == 1
    assert state["installs"][0]["protocol"] == "telnet"
    assert state["installs"][0]["helper_dir"] == SELECTED
    assert state["expected_install"][0] == {"execution": plan["execution"], "directory": SELECTED}
    assert state["health"] and state["health"][-1]["helper_dir"] == SELECTED


@pytest.mark.parametrize("home_recovers_with_history", [False, True])
async def test_missing_home_allows_reviewed_absolute_recovery_but_rechecks_old_history(recovery, home_recovers_with_history):
    manager, state = recovery
    state["missing_home"] = True
    plan = await manager.job_storage("board")
    assert plan["candidates"][0]["resolved_path"] is None
    if home_recovers_with_history:
        state.update(missing_home=False, remote_jobs=True)
        with pytest.raises(RemoteError):
            await manager.job_storage_install(**arguments(plan))
        assert state["installs"] == []
        assert manager.config.target("board")["helper_dir"] == OLD
    else:
        await manager.job_storage_install(**arguments(plan))
        assert len(state["installs"]) == 1
        assert manager.config.target("board")["helper_dir"] == SELECTED
    assert all(None not in probe["paths"] for probe in state["probes"] if probe["paths"] is not None)


@pytest.mark.parametrize("next_action", ["install", "delete"])
async def test_rejected_initial_submission_allows_directory_recovery_or_removal(recovery, monkeypatch, next_action):
    manager, state = recovery
    state["missing_home"] = True
    actions = []

    async def missing_home(client, arguments, **kwargs):
        actions.append(arguments[0])
        raise RemoteError("helper_home_unavailable", "Shell has no HOME")

    monkeypatch.setattr(JobClient, "_raw", missing_home)
    manager.taskbook.create("first", "First job", "board")
    with pytest.raises(RemoteError) as rejected:
        await manager.taskbook.invoke("first", "job.start", {"command": "sample"}, "run")
    assert actions == ["probe"]
    assert rejected.value.details["business_input"] == "not_sent"
    record_id = rejected.value.details["operation_id"]
    assert manager.store.get(record_id)["state"] == "failed"
    assert (await manager.taskbook.get("first", refresh=True))["state"] == "failed"
    assert actions == ["probe"]
    plan = await manager.job_storage("board")
    assert plan["relocation"]["allowed"] is True
    if next_action == "delete":
        remove = await manager.target_remove("board", dry_run=True)
        assert remove["can_delete"] and not remove["unknown_records"]
        assert (await manager.target_remove("board", plan_id=remove["plan_id"]))["removed"]
    else:
        await manager.job_storage_install(**arguments(plan))
        assert len(state["installs"]) == 1
    assert manager.store.get(record_id)["error"]["code"] == "helper_home_unavailable"


@pytest.mark.parametrize("existing", ["running", "uncertain", "conflict", "legacy_observed"])
async def test_failed_preflight_does_not_release_history_for_the_same_job(recovery, monkeypatch, existing):
    manager, _ = recovery
    original = manager.new_operation("job_reference", "board", job_id="same")
    if existing == "uncertain":
        manager.store.update(original["id"], state="unknown", error={"code": "connection_lost"})
    elif existing == "conflict":
        manager.store.update(original["id"], state="failed", error={"code": "job_id_conflict"})
    elif existing == "legacy_observed":
        manager.store.update(original["id"], state="running", result={"state": "running"},
                             error={"code": "helper_home_unavailable", "details": {"business_input": "not_sent"}})

    async def rejected_probe(client):
        raise RemoteError("helper_home_unavailable", "No HOME")

    monkeypatch.setattr(JobClient, "inspect", rejected_probe)
    with pytest.raises(RemoteError):
        await manager.job_start("board", "sample", job_id="same")
    plan = await manager.job_storage("board")
    assert not plan["relocation"]["allowed"]
    with pytest.raises(RemoteError) as blocked:
        await manager.job_storage_install(**arguments(plan))
    assert blocked.value.code == "helper_storage_change_blocked"
    if existing != "conflict":
        assert not (await manager.target_remove("board", dry_run=True))["can_delete"]


async def test_status_for_rejected_id_records_independent_remote_evidence(recovery, monkeypatch):
    manager, _ = recovery
    with pytest.raises(RemoteError) as rejected:
        await manager.job_start("board", "", job_id="same")

    output = "job_id\tother\nstate\trunning\n"

    async def status(client, arguments):
        assert arguments == ["status", "same"]
        return output

    monkeypatch.setattr(JobClient, "_raw", status)
    with pytest.raises(RemoteError) as malformed:
        await manager.job_status("board", "same")
    assert malformed.value.code == "helper_protocol_error"
    assert (await manager.job_storage("board"))["relocation"]["allowed"]
    output = "job_id\tsame\nstate\trunning\n"
    for _ in range(2):
        assert (await manager.job_status("board", "same"))["state"] == "running"
    rejected_record = manager.store.get(rejected.value.details["operation_id"])
    assert rejected_record["state"] == "failed" and "result" not in rejected_record
    assert sorted(r["state"] for r in manager.store.list("job_reference")) == ["failed", "running"]
    assert not (await manager.job_storage("board"))["relocation"]["allowed"]
    assert not (await manager.target_remove("board", dry_run=True))["can_delete"]


async def test_lost_start_ack_then_failed_status_never_releases_the_original_job(recovery, monkeypatch):
    manager, _ = recovery
    actions = []

    async def helper(client, arguments, **kwargs):
        action = arguments[0]
        actions.append(action)
        if action == "probe":
            return "protocol\t1\nsupported\ttrue\nstorage_protocol\t1\nlog_rotation\ttrue\n"
        if action == "start":
            raise RemoteError("connection_lost", "Lost start acknowledgement", {"outcome": "unknown"})
        assert action == "status"
        raise RemoteError("helper_home_unavailable", "Status preflight failed", {"business_input": "not_sent"})

    monkeypatch.setattr(JobClient, "_raw", helper)
    manager.taskbook.create("first", "First job", "board")
    with pytest.raises(RemoteError) as lost:
        await manager.taskbook.invoke("first", "job.start", {"command": "sample"}, "run")
    assert lost.value.details["state"] == "unknown"
    assert (await manager.taskbook.get("first", refresh=True))["state"] == "needs_attention"
    repeated = await manager.taskbook.invoke("first", "job.start", {"command": "sample"}, "run")
    assert repeated["duplicate"] and repeated["state"] == "unknown"
    assert actions == ["probe", "start", "status"]
    assert not (await manager.job_storage("board"))["relocation"]["allowed"]
    assert not (await manager.target_remove("board", dry_run=True))["can_delete"]


async def test_confirmed_status_normalizes_old_mixed_reference_after_failed_reads(recovery, monkeypatch):
    manager, _ = recovery
    error = {"code": "helper_home_unavailable", "details": {"business_input": "not_sent"}}
    ref = manager.new_operation("job_reference", "board", job_id="occupied")
    manager.store.update(ref["id"], state="running", error=error,
                         result={"job_id": "occupied", "state": "running"})
    reply = None

    async def raw(client, args):
        if reply is None:
            raise RemoteError("connection_lost", "Observation failed")
        return reply

    monkeypatch.setattr(JobClient, "_raw", raw)
    for reply in [None, "job_id\toccupied\nstate\tcancel_requested\n", "job_id\tother\nstate\tsucceeded\n"]:
        with pytest.raises(RemoteError):
            await manager.job_status("board", "occupied")
        assert not (await manager.target_remove("board", dry_run=True))["can_delete"]
        assert manager.store.get(ref["id"])["result"]["state"] == "running"
    reply = "job_id\toccupied\nstate\trunning\ncancel_requested\ttrue\n"
    await manager.job_status("board", "occupied")
    original = manager.store.get(ref["id"])
    assert original["error"] == error and original["state"] == "failed" and "result" not in original
    independent_id = original["observed_job_operation_id"]
    assert manager.store.get(independent_id)["result"]["cancel_requested"] is True
    assert not (await manager.target_remove("board", dry_run=True))["can_delete"]
    reply = "job_id\toccupied\nstate\tsucceeded\nexit_code\t0\nfinished_at\t123\n"
    await manager.job_status("board", "occupied")
    assert manager.store.get(independent_id)["state"] == "succeeded"
    assert manager.store.get(ref["id"]) == original
    assert (await manager.target_remove("board", dry_run=True))["can_delete"]
    assert not (await manager.job_storage("board"))["relocation"]["allowed"]

    manager.store.put({"id": "previous-generation", "kind": "job_reference", "target": "board",
                       "target_generation": "previous", "job_id": "occupied", "state": "running",
                       "error": error, "result": {"job_id": "occupied", "state": "running"}})
    with pytest.raises(RemoteError) as other_generation:
        await manager.job_status("board", "occupied")
    assert other_generation.value.code == "target_binding_changed"
    assert manager.store.get("previous-generation")["state"] == "running"
    assert manager.store.get(ref["id"]) == original


async def test_unknown_helper_status_on_start_preserves_uncertainty_and_legacy_guard(recovery, monkeypatch):
    manager, _ = recovery
    async def raw(client, args, **kwargs):
        if args[0] == "probe":
            return "protocol\t1\nsupported\ttrue\nstorage_protocol\t1\nlog_rotation\ttrue\n"
        assert args[0] == "start"
        return "job_id\tnew\nstate\tdone_maybe\n"

    monkeypatch.setattr(JobClient, "_raw", raw)
    with pytest.raises(RemoteError) as malformed:
        await manager.job_start("board", "sample", job_id="new")
    assert malformed.value.code == "helper_protocol_error"
    assert manager.store.get(malformed.value.details["operation_id"])["state"] == "unknown"
    legacy = manager.new_operation("job_reference", "board", job_id="legacy")
    manager.store.update(legacy["id"], state="done_maybe", result={"job_id": "legacy", "state": "done_maybe"})
    preview = await manager.target_remove("board", dry_run=True)
    assert {b["job_id"]: b["state"] for b in preview["blockers"]} == {"new": "unknown", "legacy": "unknown"}


@pytest.mark.parametrize("change", [{"uid": 1000, "username": "Administrator"}, {"home": "/different-home"}])
async def test_changed_execution_identity_during_recheck_never_changes_directory(recovery, change):
    manager, state = recovery
    plan = await manager.job_storage("board")
    state["execution"].update(change)
    with pytest.raises(RemoteError):
        await manager.job_storage_install(**arguments(plan))
    assert state["installs"] == []
    assert manager.config.target("board")["helper_dir"] == OLD


@pytest.mark.parametrize("change", [{"uid": 1000}, {"home": "/different-home"}])
async def test_different_identity_between_default_and_custom_probes_never_issues_plan(recovery, change):
    manager, state = recovery
    state["identity_changes_after_first"] = change
    before = copy.deepcopy(manager.config.read())
    with pytest.raises(RemoteError):
        await manager.job_storage("board", paths=[SELECTED])
    assert state["installs"] == []
    assert manager.config.read() == before


@pytest.mark.parametrize("bad", ["not_confirmed", "forged_path", "expired", "stale_revision", "replaced_device"])
async def test_unreviewed_or_stale_selection_never_installs(recovery, monkeypatch, bad):
    manager, state = recovery
    plan = await manager.job_storage("board")
    params = arguments(plan)
    if bad == "not_confirmed":
        params["confirmed"] = False
    elif bad == "forged_path":
        params["path"] = "/tmp/unreviewed-directory"
    elif bad == "expired":
        monkeypatch.setattr("remote_mng.core.time.time", lambda: plan["expires_at"] + 1)
    elif bad == "stale_revision":
        manager.config.put("unrelated", {"host": "127.0.0.2"})
    elif bad == "replaced_device":
        manager.config.put("board", {"protocol": "telnet", "host": "127.0.0.2"})
    before = copy.deepcopy(manager.config.read())
    with pytest.raises(RemoteError):
        await manager.job_storage_install(**params)
    assert state["installs"] == []
    assert manager.config.read() == before


@pytest.mark.parametrize("status", ["running", "unknown", "succeeded", "failed"])
async def test_even_finished_local_job_history_blocks_directory_change(recovery, status):
    manager, state = recovery
    ref = manager.new_operation("job_reference", "board", job_id="previous-job")
    manager.store.update(ref["id"], state=status)
    plan = await manager.job_storage("board")
    assert plan["relocation"]["allowed"] is False
    assert plan["relocation"]["blockers"]
    with pytest.raises(RemoteError):
        await manager.job_storage_install(**arguments(plan))
    assert state["installs"] == []
    assert manager.config.target("board")["helper_dir"] == OLD
    assert manager.store.get(ref["id"])["state"] == status


@pytest.mark.parametrize("evidence", ["existing_helper", "remote_jobs"])
async def test_existing_remote_helper_or_records_block_directory_change(recovery, evidence):
    manager, state = recovery
    state[evidence] = True
    plan = await manager.job_storage("board")
    assert plan["relocation"]["allowed"] is False
    with pytest.raises(RemoteError):
        await manager.job_storage_install(**arguments(plan))
    assert state["installs"] == []
    assert manager.config.target("board")["helper_dir"] == OLD


async def test_unobservable_old_history_is_not_treated_as_an_empty_directory(recovery):
    manager, state = recovery
    state["history_unknown"] = True
    plan = await manager.job_storage("board")
    assert plan["relocation"]["allowed"] is False
    with pytest.raises(RemoteError):
        await manager.job_storage_install(**arguments(plan))
    assert state["installs"] == []
    assert manager.config.target("board")["helper_dir"] == OLD


async def test_history_created_after_preview_is_rechecked_before_apply(recovery):
    manager, state = recovery
    plan = await manager.job_storage("board")
    ref = manager.new_operation("job_reference", "board", job_id="concurrent-job")
    manager.store.update(ref["id"], state="succeeded")
    with pytest.raises(RemoteError):
        await manager.job_storage_install(**arguments(plan))
    assert state["installs"] == []
    assert manager.config.target("board")["helper_dir"] == OLD


@pytest.mark.parametrize("evidence", ["existing_helper", "remote_jobs"])
async def test_remote_history_created_after_preview_is_rechecked_before_apply(recovery, evidence):
    manager, state = recovery
    plan = await manager.job_storage("board")
    state[evidence] = True
    with pytest.raises(RemoteError):
        await manager.job_storage_install(**arguments(plan))
    assert state["installs"] == []
    assert manager.config.target("board")["helper_dir"] == OLD


async def test_duplicate_plan_does_not_replay_install(recovery):
    manager, state = recovery
    plan = await manager.job_storage("board")
    params = arguments(plan)
    await manager.job_storage_install(**params)
    try:
        await manager.job_storage_install(**params)
    except RemoteError:
        pass
    assert len(state["installs"]) == 1


async def test_relocated_device_can_review_and_update_same_directory_again(recovery):
    manager, state = recovery
    first = await manager.job_storage("board")
    await manager.job_storage_install(**arguments(first))
    second = await manager.job_storage("board")
    assert second["target_generation"] == manager.target_check_binding("board")["target_generation"]
    assert second["plan_id"] != first["plan_id"]
    assert second["candidates"][0]["existing_helper"] is True
    assert second["relocation"]["allowed"] is False, "An installed helper blocks migration, not same-directory update"
    await manager.job_storage_install(**arguments(second))
    assert len(state["installs"]) == 2
    assert all(config["helper_dir"] == SELECTED for config in state["installs"])
    assert manager.config.target("board")["helper_dir"] == SELECTED


async def test_concurrent_preview_cannot_replace_an_applying_plan(recovery):
    manager, state = recovery
    first = await manager.job_storage("board")
    state["pause_recheck"], state["recheck_started"] = asyncio.Event(), asyncio.Event()
    pending = asyncio.create_task(manager.job_storage_install(**arguments(first)))
    try:
        await asyncio.wait_for(state["recheck_started"].wait(), 2)
        with pytest.raises(RemoteError):
            await manager.job_storage("board")
        with pytest.raises(RemoteError):
            await manager.job_storage_install(**arguments(first))
        assert state["installs"] == []
    finally:
        state["pause_recheck"].set()
        await pending
    assert len(state["installs"]) == 1
    assert manager.config.target("board")["helper_dir"] == SELECTED


async def test_manager_restart_invalidates_interrupted_install_but_allows_fresh_review(recovery):
    manager, state = recovery
    original = await manager.job_storage("board")
    record = next(item for item in manager.store.list("helper_storage_plan")
                  if item["plan_id"] == original["plan_id"])
    # A terminated process cannot execute the install exception handler. Persist
    # its last transaction, then reopen the actual Store through a new Manager.
    manager.store.update(record["id"], state="applying")
    home = manager.store.home
    await manager.close()
    restarted = Manager(home)
    try:
        recovered = restarted.store.get(record["id"])
        assert recovered["state"] == "unknown"
        assert recovered["reason"] == "local_manager_restarted"
        with pytest.raises(RemoteError) as rejected:
            await restarted.job_storage_install(**arguments(original))
        assert rejected.value.code == "helper_storage_plan_used"
        assert state["installs"] == [], "Restart must not replay the interrupted installation"
        fresh = await restarted.job_storage("board")
        assert fresh["plan_id"] != original["plan_id"]
        assert fresh["relocation"]["allowed"] is True
        await restarted.job_storage_install(**arguments(fresh))
        assert len(state["installs"]) == 1
        assert restarted.config.target("board")["helper_dir"] == SELECTED
    finally:
        await restarted.close()


async def test_saved_directory_is_reported_and_kept_when_install_fails(recovery):
    manager, state = recovery
    plan = await manager.job_storage("board")
    state["install_error"] = True
    with pytest.raises(RemoteError) as error:
        await manager.job_storage_install(**arguments(plan))
    assert error.value.code == "helper_directory_unwritable"
    assert error.value.details["configuration_saved"] is True
    assert error.value.details["helper_dir"] == SELECTED
    assert manager.config.target("board")["helper_dir"] == SELECTED
    assert len(state["installs"]) == 1
    try:
        await manager.job_storage_install(**arguments(plan))
    except RemoteError:
        pass
    assert len(state["installs"]) == 1


async def test_console_storage_preview_and_selection_require_auth_and_origin(recovery):
    manager, state = recovery
    app = web.Application()
    token = "storage-fixture-" + "a" * 40
    install_dashboard(app, manager, token, lambda: {"running": True})
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        url = "/ui/api/targets/board/helper/storage"
        assert (await client.post(url, json={})).status in {401, 403}
        auth = {"Authorization": "Bearer " + token}
        assert (await client.post(url, headers=auth, json={})).status in {400, 403}
        auth["Origin"] = str(client.make_url("/")).rstrip("/")
        response = await client.post(url, headers=auth, json={})
        assert response.status == 200
        payload = await response.json()
        assert payload["ok"]
        plan = payload["result"]
        assert state["installs"] == []
        params = arguments(plan)
        params.pop("target")
        response = await client.post(url + "/install", headers=auth, json=params)
        assert response.status == 200
        assert (await response.json())["ok"]
        assert len(state["installs"]) == 1
        assert manager.config.target("board")["helper_dir"] == SELECTED

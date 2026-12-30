"""Discovery projects shared local evidence without rerunning the remote work."""
import json
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from remote_mng.core import Manager
from remote_mng.dashboard import install_dashboard
from remote_mng.errors import RemoteError


@pytest.fixture
async def manager(tmp_path):
    manager = Manager(tmp_path)
    try:
        yield manager
    finally:
        await manager.close()


async def test_activity_search_by_current_display_name_is_bound_to_the_generation(manager):
    manager.config.put("lab", {"host": "device.invalid"})
    current = manager.lifecycle.current("lab")
    for generation in ("old", current):
        manager.store.put({"id": generation, "kind": "exec", "target": "lab", "target_generation": generation,
                           "state": "succeeded"})
    await manager.dispatch("console.call", {"action": "target.rename", "params": {
        "name": "lab", "display_name": "验证板 A", "expected_target_generation": current}})
    result = manager.activity_page(query="板 a", grouped=True)
    assert result["total"] == 1
    assert result["items"][0]["id"] == current
    assert result["items"][0]["target_display_name"] == "验证板 A"
    assert "target_display_name" not in manager.activity_page(query="old")["items"][0]


async def test_device_counts_and_drill_down_agree_across_bindings_and_job_observations(manager):
    manager.config.put("lab", {"host": "127.0.0.1"})
    generation = manager.lifecycle.current("lab")
    def save(id, kind, state, gen=generation, **metadata):
        manager.store.put({"id": id, "kind": kind, "target": "lab", "target_generation": gen,
                           "state": state, **metadata})
    save("exec", "exec", "running", created_by={"kind": "agent", "id": "debug", "name": "调试"})
    save("step", "session_step", "pending", session_id="live")
    save("old", "exec", "running", gen="replaced-device")
    save("stale-session", "session", "open")
    save("live", "session", "open")
    save("unknown-start", "job_reference", "running", job_id="unconfirmed")
    save("prior", "job_reference", "running", job_id="job", observed_at=10)
    save("active", "job_reference", "running", job_id="job", observed_at=20)
    save("other-binding", "job_reference", "succeeded", gen="old", job_id="job", observed_at=99)
    save("ended", "job_reference", "running", job_id="ended-job", observed_at=5)
    save("end-observation", "job_reference", "succeeded", job_id="ended-job", observed_at=15)
    manager.sessions["live"] = object()
    try:
        counts = manager.device_activity_counts([("lab", generation, "fingerprint")])["lab", generation]
        assert counts == {"commands": 2, "sessions": 1, "jobs": 1, "jobs_observed_at": 20}
        for kind, ids in {"command": {"exec", "step"}, "session": {"live"}, "job": {"active"}}.items():
            result = await manager.dispatch("activity.page", {"kind": kind, "state": "active",
                                           "target": "lab", "target_generation": generation})
            assert {row["id"] for row in result["items"]} == ids
            assert len(ids) == counts[kind + "s"]
        for source in ("agent", "debug", "调试"):
            assert [r["id"] for r in manager.activity_page(source=source)["items"]] == ["exec"]
        assert manager.activity_page(query="unknown-start")["items"][0]["status_group"] == "attention"
        assert manager.activity_page(query="prior")["items"][0]["state"] == "superseded"
        assert manager.activity_page(query="step")["items"][0]["session_id"] == "live"
    finally:
        manager.sessions.clear()


async def test_full_filtered_history_identical_in_console_and_rpc_without_private_payloads(manager, monkeypatch):
    secret = "private-fixture-value"
    clock = SimpleNamespace(time=lambda: moment)
    monkeypatch.setattr("remote_mng.store.time", clock)
    for i in range(150):
        moment = 1000 + i
        manager.store.put({"id": f"resource-{i}", "kind": "exec", "target": "lab", "state": "succeeded",
                           "source": "cli_or_rpc", "request_id": f"start-{i}", "command": secret,
                           "created_by": {"kind": "agent", "id": "agent-B" if i else "agent-A",
                                          "name": "调试", "token": secret}})
    manager.store.put({"id": "legacy", "kind": "session", "source": "cli_or_rpc", "state": "closed"})
    manager.store.put({"id": "upload", "kind": "transfer", "target": "lab", "state": "succeeded",
                       "direction": "upload", "source": "developer_console", "local_path": secret,
                       "remote_path": "/opt/incoming/Release.tar.gz"})
    manager.store.put({"id": "browser-submit", "kind": "console_file_request", "target": "lab", "state": "accepted",
                       "request_id": "browser-request", "operation_id": "upload"})
    filters = {"target": "lab", "source": "agent-A", "state": "finished", "limit": 1}
    expected = await manager.dispatch("activity.page", filters)
    assert expected["total"] == 1 and expected["items"][0]["request_id"] == "start-0"
    assert secret not in json.dumps(expected)
    interval = manager.activity_page(since=1001, until=1004, source="agent-B", limit=1, offset=1)
    assert interval["total"] == 3 and [row["id"] for row in interval["items"]] == ["resource-2"]
    assert manager.activity_page(source="agent-B", limit=2)["next_offset"] == 2
    assert manager.activity_page(source="agent-B", offset=155)["total"] == 149
    assert manager.activity_page(source="agent-B", offset=155)["items"] == []
    assert manager.activity_page(source="unknown")["items"][0]["id"] == "legacy"
    transfer = manager.activity_page(kind="transfer", query="browser-request")
    assert transfer["total"] == 1 and transfer["items"][0]["id"] == "upload"
    assert transfer["items"][0]["source"]["kind"] == "console"
    assert transfer["items"][0]["label"] == "Release.tar.gz"
    assert "remote_path" not in transfer["items"][0]
    assert manager.activity_page(kind="transfer", query="incoming/release") == transfer
    assert secret not in json.dumps(transfer)
    app = web.Application()
    token = "local-test-" + "x" * 48
    install_dashboard(app, manager, token, lambda: {})
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        response = await client.get("/ui/api/activities", params={**filters, "since": 1000, "until": 1001}, headers={"Authorization": "Bearer " + token})
        assert (await response.json())["result"] == expected
    for invalid in ({"limit": True}, {"offset": -1}, {"since": True}, {"until": -1}, {"until": 8, "since": 8}, {"kind": "' or 1=1"}, {"source": []}):
        with pytest.raises(RemoteError) as err:
            await manager.dispatch("activity.page", invalid)
        assert err.value.code == "invalid_params"


async def test_one_relay_receipt_matches_both_devices_and_the_original_source_path(manager):
    manager.store.put({
        "id": "relay-1", "kind": "transfer", "direction": "relay", "state": "succeeded",
        "source_target": "builder", "source_target_generation": "source-generation",
        "source_remote_path": "/var/relay-input/old-name.tgz",
        "target": "receiver", "target_generation": "destination-generation",
        "remote_path": "/incoming/new-name.tgz", "request_id": "relay-request",
        "created_at": 1, "updated_at": 2,
    })
    page = manager.activity_page(kind="transfer")
    assert page["total"] == 1
    item = page["items"][0]
    assert item["id"] == "relay-1" and item["direction"] == "relay"
    assert item["targets"] == [{"target": "builder", "target_generation": "source-generation"},
                               {"target": "receiver", "target_generation": "destination-generation"}]
    assert item["label"] == "new-name.tgz" and "source_remote_path" not in item
    assert manager.activity_page(kind="transfer", query="relay-input") == page
    assert manager.activity_page(kind="transfer", query="receiver") == page
    for device in item["targets"]:
        result = manager.activity_page(kind="transfer", **device)
        assert result["total"] == 1 and result["items"][0]["id"] == item["id"]
        assert result["items"][0]["target"] == device["target"]
    assert manager.activity_page(kind="transfer", target="receiver", target_generation="source-generation")["total"] == 0


async def test_workflow_and_test_rows_use_the_original_run_and_bound_device_roles(manager):
    run = {"id": "workflow-run", "workflow_id": "shared", "request_id": "launch",
           "name": "打包上传", "state": "waiting", "created_at": 1, "updated_at": 2,
           "bindings": {"one": "lab", "two": "board", "workspace": "/private/project"},
           "target_bindings": {"one": {"target_generation": "lab-old"}, "two": {"target_generation": "board-current"}}}
    test = {"id": "test-run", "request_id": "qa", "target": "board", "target_generation": "board-current",
            "test": "smoke", "state": "completed", "verdict": "fail", "session_id": "session-used"}
    with manager.store.db as db:
        db.execute("INSERT INTO workflow_runs VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   ("workflow-run", "shared", "launch", 1, "打包上传", "waiting", "", 1, 2, json.dumps(run), "{}"))
        db.execute("INSERT INTO testing_runs VALUES (?,?,?,?,?)", ("test-run", "board", "qa", "", json.dumps(test)))
    page = manager.activity_page(target="board", target_generation="board-current", state="attention")
    assert page["total"] == 2 and "/private/project" not in json.dumps(page)
    rows = {r["kind"]: r for r in page["items"]}
    assert rows["workflow"]["id"] == "workflow-run" and rows["workflow"]["target"] == "board"
    assert rows["test"]["session_id"] == "session-used"
    assert manager.activity_page(target="lab", target_generation="board-current")["total"] == 0
    assert manager.activity_page(query="打包上传")["total"] == 1


async def test_unified_workflow_history_includes_local_deleted_runs_and_keeps_details_private(manager):
    local = {"id": "local", "workflow_id": "deleted", "request_id": "local-request", "state": "failed",
             "name": "本地编译", "created_at": 2, "updated_at": 3, "bindings": {"work": "/private/build"},
             "target_bindings": {},
             "steps": [{"state": "failed", "label": "本地编译",
                        "diagnostic": {"location": "/private/build", "reason": "private failure detail"}}]}
    remote = {"id": "remote", "workflow_id": "active", "request_id": "remote-request", "state": "waiting",
              "name": "部署", "created_at": 1, "updated_at": 2, "bindings": {"dev": "lab"},
              "target_bindings": {"dev": {"target_generation": "lab-identity"}},
              "steps": [{"id": "upload", "state": "waiting", "label": "传包",
                         "conflict": {"destination_location": "lab", "destination_path": "/private/deploy"}}]}
    with manager.store.db as db:
        for run in (local, remote):
            db.execute("INSERT INTO workflow_runs VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (run["id"], run["workflow_id"], run["request_id"], 1, run["name"], run["state"], "",
                        run["created_at"], run["updated_at"], json.dumps(run), "{}"))

    first = manager.activity_page(kind="workflow", limit=1)
    assert first["total"] == 2 and first["next_offset"] == 1
    item = first["items"][0]
    assert item["id"] == local["id"] and item["workflow_deleted"] is True
    assert item["targets"] == []
    assert item["workflow_issue"] == {"step_number": 1, "state": "failed"}
    assert "private" not in json.dumps(first)
    assert manager.activity_page(kind="workflow", query="本地编译")["total"] == 1

    second = manager.activity_page(kind="workflow", limit=1, offset=first["next_offset"])
    assert second["items"][0]["id"] == remote["id"]
    assert second["items"][0]["workflow_conflict"] == {"step_id": "upload", "step_number": 1}
    assert "private" not in json.dumps(second)
    assert [row["id"] for row in manager.activity_page(kind="workflow", target="lab")["items"]] == [remote["id"]]

    # The per-workflow list continues to provide its existing diagnostic and
    # conflict details to the callers that explicitly opened that workflow.
    assert manager.workflows.runner.list("deleted")["runs"][0]["issue"]["location"] == "/private/build"
    assert manager.workflows.runner.list("active")["runs"][0]["conflict"]["destination_path"] == "/private/deploy"


async def test_group_workflow_children_before_paging_without_losing_filter_hits(manager):
    for key in ("first", "retry", "manual"):
        manager.store.put({"id": key, "kind": "exec", "state": "succeeded", "target": "lab"})
    run = {"id": "parent", "workflow_id": "wf", "request_id": "once", "name": "快查", "state": "succeeded",
           "target_bindings": {"board": {"target_generation": "g"}}, "bindings": {"board": "lab"},
           "created_at": 1, "updated_at": 2, "steps": [{"id": "check", "state": "succeeded",
               "resource": {"operation_id": "retry"}, "attempts": [{"resource": {"operation_id": "first"}}],
               "evidence": {"operation_id": "manual"}}]}
    with manager.store.db as db:
        db.execute("INSERT INTO workflow_runs VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   ("parent", "wf", "once", 1, run["name"], "succeeded", "", 1, 2, json.dumps(run), "{}"))
    read = manager.activity_page
    assert read()["total"] == 4
    page = await manager.dispatch("activity.page", {"grouped": True, "limit": 1})
    assert page["total"] == 2 and page["next_offset"] == 1
    rows = page["items"] + read(grouped=True, offset=1)["items"]
    assert {row["id"] for row in rows} == {"parent", "manual"}
    assert next(row for row in rows if row["id"] == "parent")["operation_count"] == 2
    assert read(grouped=True, target="lab")["total"] == 2
    assert read(grouped=True, kind="command")["total"] == 3
    for op in ("first", "retry"):
        single = read(grouped=True, query=op)
        assert single["total"] == 1 and single["items"][0]["workflow_run_id"] == "parent"
    with pytest.raises(RemoteError):
        read(grouped="true")
    with manager.store.db as db:
        db.execute("DELETE FROM workflow_runs WHERE id='parent'")
    assert read(grouped=True)["total"] == 3


async def test_history_job_logs_check_device_identity_on_every_read(manager, monkeypatch):
    from unittest.mock import AsyncMock

    manager.config.put("lab", {"host": "127.0.0.1"})
    original = manager.lifecycle.current("lab")
    log_read = AsyncMock(return_value={"data": "first page"})
    monkeypatch.setattr(manager, "dispatch", log_read)
    token = "local-test-" + "a" * 48
    app = web.Application()
    install_dashboard(app, manager, token, lambda: {})
    query = {"kind": "job", "target": "lab", "generation": original, "job_id": "build"}
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        headers = {"Authorization": "Bearer " + token}
        first = await client.get("/ui/api/logs", params=query, headers=headers)
        assert (await first.json())["result"] == {"data": "first page"}
        manager.config.put("lab", {"host": "127.0.0.2"})
        second = await client.get("/ui/api/logs", params={**query, "offset": 10}, headers=headers)
        assert (await second.json())["error"]["code"] == "target_binding_changed"
    assert log_read.await_count == 1 and log_read.await_args.args[0] == "job.logs"

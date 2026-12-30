"""No web console, real isolated SSH, SFTP and TI endpoints."""
import asyncio
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from remote_mng import board_actions as board
from remote_mng import cli, mcp_server
from remote_mng.board_project import validate_chain as _validate_chain
from remote_mng.client import Client
from remote_mng.config import atomic_json
from remote_mng.core import Manager
from remote_mng.demo import definition
from remote_mng.demo_devices import devices
from remote_mng.errors import RemoteError
from remote_mng.testing_simulator import CTPSimulator
from remote_mng.workflow_definition import validate_definition


BINDINGS = {"buildhost": "demo-build", "loader": "demo-loader", "tester": "sim-ssh"}


def test_report_cli_does_not_load_device_transports():
    # Exercise a cold CLI, outside this module's manager and simulator imports.
    probe = """
import sys
from remote_mng.cli import build_parser
args = build_parser().parse_args(["--no-autostart", "--json", "verify", "report", "a" * 32])
assert args.group == "verify" and args.action == "report"
print(",".join(sorted({"asyncssh", "telnetlib3", "remote_mng.workflow_execution"} & set(sys.modules))))
"""
    result = subprocess.run([sys.executable, "-I", "-c", probe], check=True, capture_output=True, text=True, timeout=20)
    assert result.stdout.strip() == ""


@pytest.fixture
async def lab(tmp_path):
    home = tmp_path / "state"
    home.mkdir()
    project = tmp_path / "workspace"
    project.mkdir()
    simulator = CTPSimulator(tmp_path / "testing")
    async with devices(tmp_path / "devices") as targets:
        try:
            await simulator.start()
            config = simulator.document()
            config["targets"].update(targets)
            atomic_json(home / "config.json", config)
            manager = Manager(home)
            try:
                yield manager, str(project)
            finally:
                await manager.close()
        finally:
            await simulator.close()


async def bind(manager, project, suite, name="board-a", bindings=BINDINGS):
    call = manager.dispatch
    params = {"project": project, "suite": suite, "target": name, "settings": {"bindings": bindings}}
    preview = await call("project.bind", params)
    assert preview["state"] == "preview"
    result = await call("project.bind", {**params, "review_token": preview["review_token"]})
    assert preview["binding_id"] == result["binding_id"] and preview["binding_id"]
    assert preview["binding_generations"] == result["binding_generations"]
    return result


async def test_shell_only_board_rejecting_sftp_keeps_terminal_and_file_permissions_separate(lab):
    manager, _ = lab
    with pytest.raises(RemoteError) as denied:
        await manager.dispatch("file.list", {"target": "sim-ssh", "remember": True})
    assert denied.value.code == "unsupported"
    assert denied.value.details["diagnostic"]["stage"] == "sftp"
    assert denied.value.details["diagnostic"]["business_input"] == "not_sent"
    assert "last_directory" not in manager.file_endpoint("sim-ssh")


async def test_review_of_same_board_and_recipe_identifies_replaced_binding(lab):
    manager, project = lab
    await board.save_recipe(manager.dispatch, project, "smoke", definition=definition())
    first = await bind(manager, project, "smoke")
    flow = await manager.dispatch("workflow.get", {"id": first["workflow_id"]})
    assert flow["role_tests"] == {"tester": ["sim-prbs"]}
    assert flow["role_actions"]["tester"] == ["test"]
    assert "role_tests" not in flow["definition"]
    opts = {"project": project, "suite": "smoke", "target": "board-a"}
    plan = await manager.dispatch("verify.preflight", {"selection": opts})
    assert plan["binding_id"] == first["binding_id"]
    second = await bind(manager, project, "smoke", bindings={**BINDINGS, "tester": "sim-telnet"})
    changed = await manager.dispatch("verify.preflight", {"selection": opts})
    assert plan["workflow_id"] == changed["workflow_id"] and plan["recipe_sha256"] == changed["recipe_sha256"]
    assert first["binding_id"] != second["binding_id"] == changed["binding_id"]
    assert plan["binding_generations"]["tester"] != changed["binding_generations"]["tester"]
    with pytest.raises(RemoteError) as exc:
        await manager.dispatch("verify.start", {"selection": opts, "review_token": plan["review_token"],
                                               "request_id": "original"})
    assert exc.value.code == "workflow_review_changed"
    assert manager.workflows.runner.list()["total"] == 0


async def test_editor_previews_batch_and_rejects_changed_order_before_first_dispatch(lab, monkeypatch):
    manager, project = lab
    await board.save_recipe(manager.dispatch, project, "smoke", definition=definition())
    await bind(manager, project, "smoke")
    await bind(manager, project, "smoke", "board-b", {**BINDINGS, "tester": "sim-telnet"})

    async def call(client, method, params):
        return await manager.dispatch(method, params)

    monkeypatch.setattr(Client, "call", call)
    parser = cli.build_parser()
    base = ["verify", "batch", "--project", project, "--suite", "smoke"]
    targets = ["--target", "board-a", "--target", "board-b"]
    plan = await cli.dispatch(parser.parse_args(base + targets + ["--preview"]))
    assert [r["target"] for r in plan["boards"]] == ["board-a", "board-b"]
    context = await manager.dispatch("project.context", {"project": project, "suite": "smoke"})
    by_target = {row["target"]: row for row in context["suites"][0]["targets"]}
    for item in plan["boards"]:
        row = by_target[item["target"]]
        assert item["binding_id"] == row["binding_id"]
        assert item["devices"] == row["devices"] and item["workflow_id"] == row["workflow_id"]
        assert item["binding_generations"] == row["binding_generations"]
        assert set(item["binding_generations"]) == set(item["devices"]) == set(BINDINGS)
    assert manager.workflows.runner.list()["total"] == 0
    server = mcp_server.create_server(manager.config.home)
    args = {"project": project, "suite": "smoke", "targets": targets[1::2]}
    result = await server.call_tool("verify_batch_preview", args)
    assert not result.is_error and json.loads(result.content[0].text) == plan
    run = ["--review-token", plan["review_token"], "--request-id", "editor-1"]
    with pytest.raises(RemoteError) as exc:
        await cli.dispatch(parser.parse_args(base + targets[2:] + targets[:2] + run))
    assert exc.value.code == "workflow_review_changed"
    assert manager.workflows.runner.list()["total"] == 0
    receipt = await cli.dispatch(parser.parse_args(base + targets + run))
    assert receipt["state"] == "succeeded"
    assert (await board.observe(manager.dispatch, None, request_id="editor-1")) == receipt
    assert manager.workflows.runner.list()["total"] == 2


async def test_editor_pinned_file_transfer(lab, monkeypatch):
    manager, project = lab
    package = Path(project) / "firmware.bin"
    package.write_bytes(b"firmware")
    digest = hashlib.sha256(package.read_bytes()).hexdigest()
    binding = manager.target_check_binding("demo-loader")

    async def call(client, method, params):
        return await manager.dispatch(method, params)

    monkeypatch.setattr(Client, "call", call)
    args = ["file", "upload", "demo-loader", str(package), "/in/board.pkg", "--expected-generation",
            binding["target_generation"], "--expected-fingerprint", binding["target_config_fingerprint"],
            "--source-sha256", digest, "--wait", "--request-id"]
    parser = cli.build_parser()
    with pytest.raises(RemoteError) as exc:
        await cli.dispatch(parser.parse_args([*args[:6], "replaced", *args[7:], "stale"]))
    assert exc.value.code == "target_binding_changed"
    package.write_bytes(b"replaced")
    drift = await cli.dispatch(parser.parse_args([*args, "changed"]))
    assert drift["state"] == "failed" and drift["error"]["code"] == "source_changed"
    package.write_bytes(b"firmware")
    sent = await cli.dispatch(parser.parse_args([*args, "send"]))
    assert sent["state"] == "succeeded"
    probe = ["file", "list", "demo-loader", "/in/board.pkg", "--inspect-file", *args[5:9]]
    check = await cli.dispatch(parser.parse_args(probe))
    assert check["exists"] and check["sha256"] == digest and check["bytes"] == 8
    saved = Path(project) / "original.bin"
    saved.write_bytes(b"updated")
    download = ["file", "download", "demo-loader", "/in/board.pkg", str(saved), *args[5:9],
                "--overwrite", "--wait", "--destination-sha256"]
    old = hashlib.sha256(b"earlier").hexdigest()
    current = hashlib.sha256(saved.read_bytes()).hexdigest()
    for index, (dest, source) in enumerate(((old, digest), (current, old))):
        refused = await cli.dispatch(parser.parse_args([
            *download, dest, "--source-sha256", source, "--request-id", "changed-download-" + str(index)]))
        assert refused["state"] != "succeeded" and saved.read_bytes() == b"updated"
    server = mcp_server.create_server(manager.config.home)
    remote = await server.call_tool("file_list", {"target": "demo-loader", "path": "/in/board.pkg",
                                                  "inspect_file": True})
    assert json.loads(remote.content[0].text) == check
    result = await server.call_tool("file_download", {
        "overwrite": True, "expected_source_sha256": digest, "expected_destination_sha256": current,
        "target": "demo-loader", "local_path": str(saved), "remote_path": "/in/board.pkg",
        "expected_target_generation": binding["target_generation"],
        "expected_target_config_fingerprint": binding["target_config_fingerprint"], "request_id": "get"})
    assert not result.is_error
    await manager.operation_wait(json.loads(result.content[0].text)["id"])
    assert saved.read_bytes() == b"firmware"


@pytest.mark.parametrize("legacy", [False, True])
async def test_adding_unrelated_device_does_not_invalidate_reviewed_board(lab, legacy):
    manager, project = lab
    call = manager.dispatch
    await board.save_recipe(call, project, "smoke", definition=definition())
    await bind(manager, project, "smoke")
    db = manager.workflows.runner.db
    if legacy:
        # A v0.43.0 binding only recorded the original full review.
        with db:
            db.execute("UPDATE board_projects SET snapshot=json_remove(snapshot, '$.scope_pin')")
    assert (await call("project.context", {"project": project}))["next"] == "verify run"
    assert db.execute("SELECT json_extract(snapshot,'$.scope_pin') FROM board_projects").fetchone()[0]
    await call("console.call", {"action": "target.enroll", "params": {"connection": "telnet 127.0.0.87 12745"}})
    context = await call("project.context", {"project": project})
    assert context["suites"][0]["targets"][0]["ready"], context["suites"][0]["targets"][0].get("reason")
    assert context["next"] == "verify run"
    current = manager.config.read()
    profile = current["testing"]["devices"]["sim-ssh"]["profile"]
    current["profiles"][profile]["prompt"] = "other>"
    atomic_json(manager.config.path, current)
    changed = (await call("project.context", {"project": project}))["suites"][0]["targets"][0]
    assert not changed["ready"] and changed["reason"] == "project_binding_changed"


async def test_changed_legacy_binding_is_never_upgraded_by_guessing(lab):
    manager, project = lab
    await board.save_recipe(manager.dispatch, project, "smoke", definition=definition())
    await bind(manager, project, "smoke")
    db = manager.workflows.runner.db
    with db:
        db.execute("UPDATE board_projects SET snapshot=json_remove(snapshot, '$.scope_pin')")
    current = manager.config.read()
    current["testing"]["devices"]["sim-ssh"]["resources"] = ["changed"]
    atomic_json(manager.config.path, current)
    context = await manager.dispatch("project.context", {"project": project})
    assert context["suites"][0]["targets"][0]["reason"] == "project_binding_changed"
    assert not db.execute("SELECT json_extract(snapshot,'$.scope_pin') FROM board_projects").fetchone()[0]


async def test_complete_run_and_drift(lab):
    manager, project = lab
    call = manager.dispatch
    saved = await board.save_recipe(call, project, "smoke", definition=definition())
    context = await call("project.context", {"project": project})
    assert context["next"] == "project bind"
    assert context["suites"][0]["role_tests"] == {"tester": ["sim-prbs"]}
    assert context["suites"][0]["role_actions"] == {
        "buildhost": ["download", "exec"], "loader": ["exec", "upload"], "tester": ["test"]}
    await bind(manager, project, "smoke")
    assert (await call("project.context", {"project": project}))["next"] == "verify run"
    plan = board.selection(project)
    pending = await board.execute(call, plan, "first", wait=0)
    result = await board.observe(call, request_id="first", wait=35)
    assert pending["id"] == result["id"] and result["verdict"] == "pass", result
    assert result["test_verdict"] == "pass" and result["devices"] == BINDINGS
    page = await call("workflow.runs", {"id": result["workflow_id"], "limit": 1})
    archived = page["runs"][0]["project_board"]
    assert set(archived) == {"suite", "target", "recipe_sha256", "devices"}
    assert archived["suite"] == "smoke" and archived["target"] == result["verification"]["target"]
    assert archived["recipe_sha256"] == result["verification"]["recipe_sha256"]
    assert set(archived["devices"]) == set(BINDINGS)
    for key, name in BINDINGS.items():
        actual = manager.target_check_binding(name)
        assert archived["devices"][key] == {k: actual[k] for k in ("target_generation", "target_config_fingerprint")}
    steps = {s["id"]: s for s in result["evidence"]}
    assert steps["build"]["sha256"] == steps["send"]["sha256"] and steps["send"]["verification"] == "sha256"
    assert steps["verify"]["version_matched"] and steps["test"]["test_run_id"]
    assert (await board.execute(call, plan, "first"))["id"] == result["id"]
    learned = await board.save_recipe(call, project, "learned", run_id=result["id"])
    assert learned["recipe_sha256"] == saved["recipe_sha256"]
    exported = await board.export(call, result["id"], project + "/report.json")
    for file in (learned, exported):
        assert file["sha256"] == hashlib.sha256(Path(file["output"]).read_bytes()).hexdigest()
    with pytest.raises(RemoteError, match="已存在"):
        await board.export(call, result["id"], project + "/report.json")
    atomic_json(Path(saved["output"]), definition(True))
    with pytest.raises(RemoteError) as error:
        await board.execute(call, board.selection(project, "smoke"), "drift")
    assert error.value.code == "suite_changed"
    assert (await board.execute(call, plan, "first"))["id"] == result["id"]
    assert manager.workflows.runner.list()["total"] == 1
    rebound = await bind(manager, project, "smoke", bindings={})
    assert rebound["devices"] == BINDINGS
    failed = await board.execute(call, board.selection(project, "smoke"), "new-recipe")
    assert failed["verdict"] == "fail" and failed["baseline"] == result["id"]
    assert "recipe_sha256" in failed["changed"] and "version_id" in failed["changed"]


async def test_stale_load_is_not_a_test_result(lab):
    manager, project = lab
    call = manager.dispatch
    await board.save_recipe(call, project, "stale", definition=definition(True))
    await bind(manager, project, "stale")
    result = await board.execute(call, board.selection(project), "old-package")
    assert result["verdict"] == "fail" and result["test_verdict"] == "not_evaluated"
    steps = {s["id"]: s for s in result["evidence"]}
    assert steps["load"]["state"] == "succeeded"
    assert steps["verify"]["expected_version"] != steps["verify"]["version_id"]
    assert steps["test"]["state"] == "skipped" and "test_run_id" not in steps["test"]
    with pytest.raises(RemoteError, match="证据完整"):
        await board.save_recipe(call, project, "bad", run_id=result["id"])


async def test_busy_board_and_explicit_batch(lab):
    manager, project = lab
    call = manager.dispatch
    await board.save_recipe(call, project, "regression", definition=definition())
    await bind(manager, project, "regression")
    await bind(manager, project, "regression", "board-b", {**BINDINGS, "tester": "sim-telnet"})
    with pytest.raises(RemoteError) as error:
        await board.execute(call, board.selection(project), "ambiguous")
    assert error.value.code == "target_selection_required"
    current = await board.execute(call, board.selection(project, target="board-a"), "one", wait=0)
    with pytest.raises(RemoteError) as error:
        manager.testing.guard_target("demo-loader", "exec.start")
    assert error.value.code == "board_busy"
    with pytest.raises(RemoteError) as error:
        await board.execute(call, board.selection(project, target="board-b"), "two")
    assert error.value.code == "board_busy" and error.value.details["run_id"] == current["id"]
    assert (await board.observe(call, current["id"], wait=35))["verdict"] == "pass"
    result = await board.batch(call, project, "regression", ["board-a", "board-b"], request_id="pair")
    assert result["state"] == "succeeded", result
    assert result["runs"][1]["baseline"] == result["runs"][0]["id"]
    for child in result["runs"]:
        assert all(row["started_at"] <= row["finished_at"] for row in child["evidence"]
                   if row["state"] == "succeeded")
    assert (await board.batch(call, project, "regression", ["board-a", "board-b"], request_id="pair")) == result
    assert (await board.observe(call, request_id="pair")) == result
    with pytest.raises(RemoteError) as conflict:
        await board.batch(call, project, "regression", ["board-b", "board-a"], request_id="pair")
    assert conflict.value.code == "request_conflict"
    assert manager.workflows.runner.list()["total"] == 3
    await bind(manager, project, "regression", "board-c")
    with pytest.raises(RemoteError) as duplicate:
        await board.batch(call, project, "regression", ["board-a", "board-c"], request_id="duplicate")
    assert duplicate.value.code == "duplicate_board"
    assert manager.workflows.runner.list()["total"] == 3


def test_version_gate_must_propagate_failure_even_for_unordered_recipes():
    doc = definition()
    doc["steps"].reverse()
    _validate_chain(validate_definition(doc), "verify")
    wrong_host = definition(True)
    wrong_host["steps"][-2].update(role="buildhost", action="read-build-id")
    with pytest.raises(RemoteError, match="接收包"):
        _validate_chain(validate_definition(wrong_host), "verify")
    circular = definition(True)
    circular["steps"][2]["needs"] = ["build"]
    circular["steps"][1].update(role="loader", action="read-running-id", needs=["load"])
    circular["steps"][4]["needs"] = ["version"]
    with pytest.raises(RemoteError, match="预期包版本"):
        _validate_chain(validate_definition(circular), "verify")
    doc = definition()
    doc["steps"].insert(-1, {"id": "summary", "role": "loader", "kind": "report", "label": "观察",
                              "action": "finished", "needs": ["verify"], "when": "settled"})
    doc["steps"][-1]["needs"] = ["summary"]
    with pytest.raises(RemoteError) as error:
        _validate_chain(validate_definition(doc), "verify")
    assert error.value.code == "version_gate_required"
    doc = definition()
    doc["roles"].append({"kind": "workspace", "key": "project", "label": "项目"})
    doc["steps"][-2].update(kind="local", role="project")
    with pytest.raises(RemoteError) as error:
        _validate_chain(validate_definition(doc), "verify")
    assert error.value.code == "version_gate_required"


async def test_unknown_keeps_reservation_and_recovers_only_original_ti(lab):
    manager, project = lab
    call = manager.dispatch
    doc = definition()
    doc["steps"][-1]["parameters"]["outcome"] = "drop"
    await board.save_recipe(call, project, "drop", definition=doc)
    await bind(manager, project, "drop")
    options = board.selection(project)
    pending = await board.execute(call, options, "lost")
    assert pending["state"] == pending["verdict"] == "unknown"
    tid = pending["evidence"][-1]["test_run_id"]
    with pytest.raises(RemoteError) as blocked:
        manager.testing.guard_target("demo-loader", "exec.start")
    assert blocked.value.code == "board_busy"
    context = await call("project.context", {"project": project})
    held = context["suites"][0]["targets"][0]
    assert not held["ready"] and held["reason"] == "board_busy" and held["run_id"] == pending["id"]
    assert context["next"] == held["next"] == "verify resume"
    assert (await board.observe(call, request_id="lost"))["id"] == pending["id"]
    await asyncio.sleep(.3)
    await call("test.reconcile", {"id": tid})
    async with asyncio.timeout(12):
        while manager.testing.get(tid)["state"] != "completed":
            await asyncio.sleep(.03)
    observed = await board.observe(call, pending["id"])
    assert observed["available_test_result"]["test_run_id"] == tid
    await call("workflow.approve", {"run_id": pending["id"], **observed["available_test_result"]})
    recovered = await board.observe(call, pending["id"], wait=15)
    assert recovered["verdict"] == "pass" and recovered["evidence"][-1]["late_verdict"]
    assert recovered["evidence"][-1]["test_run_id"] == tid
    assert manager.workflows.runner.list()["total"] == 1
    manager.testing.guard_target("demo-loader", "exec.start")


async def test_batch_survives_client_exit_and_waits_for_each_manual_checkpoint(lab):
    manager, project = lab
    call = manager.dispatch
    doc = definition()
    doc["steps"][0]["needs"] = ["approve"]
    doc["steps"].insert(0, {"id": "approve", "kind": "confirm", "label": "人工确认",
                            "role": "loader", "needs": [], "when": "success", "action": "核实板卡"})
    await board.save_recipe(call, project, "manual", definition=doc)
    await bind(manager, project, "manual")
    await bind(manager, project, "manual", "board-b", {**BINDINGS, "tester": "sim-telnet"})
    initial = await board.batch(call, project, "manual", ["board-a", "board-b"], request_id="review", wait=0)
    assert initial["state"] == "running"
    first = await board.observe(call, request_id="review", wait=12)
    assert first["state"] == "waiting" and first["not_started"] == ["board-b"]
    assert first["runs"][0]["next"] == "workflow approve"
    await call("workflow.approve", {"run_id": first["runs"][0]["id"], "step_id": "approve"})
    second = await board.observe(call, request_id="review", wait=12)
    assert second["state"] == "waiting" and second["not_started"] == []
    assert second["runs"][0]["verdict"] == "pass" and second["runs"][1]["state"] == "waiting"
    await call("workflow.approve", {"run_id": second["runs"][1]["id"], "step_id": "approve"})
    final = await board.observe(call, request_id="review", wait=12)
    assert final["state"] == "succeeded" and manager.workflows.runner.list()["total"] == 2


async def test_busy_ti_wins_during_project_snapshot(lab, monkeypatch):
    import threading
    from remote_mng import workbench
    manager, project = lab
    call = manager.dispatch
    await board.save_recipe(call, project, "check", definition=definition())
    await bind(manager, project, "check")
    started, release = threading.Event(), threading.Event()
    def heads(context):
        started.set()
        release.wait(10)
        return {}
    monkeypatch.setattr(workbench, "source_heads", heads)
    running = asyncio.create_task(board.execute(call, board.selection(project), "busy"))
    try:
        assert await asyncio.to_thread(started.wait, 10)
        direct = manager.testing.submit("sim-ssh", "sim-prbs", {"duration": 1}, "direct")
    finally:
        release.set()
    with pytest.raises(RemoteError) as conflict:
        await running
    assert conflict.value.code == "test_resource_busy" and direct["id"] in conflict.value.details["runs"]
    assert manager.workflows.runner.list()["total"] == 0


async def test_deploy_and_token_prevent_local_input_switch(lab):
    manager, project = lab
    call = manager.dispatch
    doc = definition()
    doc["steps"].pop()
    doc["roles"].pop()
    doc["roles"].append({"kind": "workspace", "key": "project", "label": "项目"})
    doc["steps"][2].update(from_role="project", source="board.pkg")
    package = Path(project) / "board.pkg"
    package.write_bytes(b"input")
    await board.save_recipe(call, project, "deploy", definition=doc)
    settings = {k: v for k, v in BINDINGS.items() if k != "tester"}
    await bind(manager, project, "deploy", bindings=settings)
    context = await call("project.context", {"project": project})
    assert context["next"] == "deploy"
    [suite] = context["suites"]
    assert suite["mode"] == "deploy"
    assert suite["targets"][0]["artifact"] == {"name": "board.pkg", "workspace": str(Path(project))}
    deploy = board.selection(project, artifact="board.pkg", mode="deploy")
    token = (await call("verify.preflight", {"selection": deploy}))["review_token"]
    package.write_bytes(b"changed")
    with pytest.raises(RemoteError) as stale:
        await board.execute(call, deploy, "changed", review_token=token)
    assert stale.value.code == "workflow_review_changed"
    with pytest.raises(RemoteError) as wrong_mode:
        await board.execute(call, board.selection(project), "not-a-test")
    assert wrong_mode.value.code == "verification_suite_required"
    assert manager.workflows.runner.list()["total"] == 0
    normal = definition()
    normal["steps"].pop()
    normal["roles"].pop()
    await board.save_recipe(call, project, "load", definition=normal)
    await bind(manager, project, "load", bindings=settings)
    result = await board.execute(call, board.selection(project, "load", mode="deploy"), "load-only")
    assert result["verdict"] == "deployed" and result["test_verdict"] == "not_evaluated"


async def test_existing_workflow_adopts_only_reviewed_default(lab):
    manager, project = lab
    call = manager.dispatch
    flow = await call("workflow.save", {"definition": definition()})
    bound = await call("workflow.bind", {"id": flow["id"], "revision": flow["revision"], "bindings": BINDINGS})
    ref = {"id": flow["id"], "revision": bound["revision"]}
    saved = await call("workflow.environment-save", {**ref, "name": "默认", "environment_revision": 0,
        "request_id": "choose", "run_settings": {"bindings": {"tester": "sim-telnet"}}, "make_default": True})
    selection = board.selection(workflow=flow["id"])
    preview = await call("verify.preflight", {"selection": selection})
    assert preview["source"] == "default" and preview["environment_id"] == saved["environment_id"]
    assert preview["steps"][-1]["location"] == "sim-telnet"
    assert (await call("workflow.preflight", ref))["steps"][-1]["location"] == "sim-ssh"
    with pytest.raises(RemoteError) as unreviewed:
        await board.execute(call, selection, "without-review")
    assert unreviewed.value.code == "workflow_review_required"
    await call("workflow.environment-default", {**ref, "environment_revision": 1,
               "environment_id": None, "request_id": "clear"})
    with pytest.raises(RemoteError) as changed:
        await board.execute(call, selection, "changed", review_token=preview["review_token"])
    assert changed.value.code == "workflow_review_changed"
    assert manager.workflows.runner.list()["total"] == 0


@pytest.mark.parametrize("mode", ["cli", "mcp", "compact"])
async def test_native_agent_contracts(lab, monkeypatch, mode):
    manager, project = lab
    await board.save_recipe(manager.dispatch, project, "smoke", definition=definition())
    await bind(manager, project, "smoke")

    async def call(self, name, params):
        assert name != "console.call" and not name.startswith("server.ui")
        return await manager.dispatch(name, params)

    monkeypatch.setattr(Client, "call", call)
    if mode == "cli":
        parser = cli.build_parser()
        result = await cli.dispatch(parser.parse_args(["verify", "run", "--project", project, "--request-id", mode]))
        recovered = await cli.dispatch(parser.parse_args(["verify", "resume", "--request-id", mode]))
    else:
        server = mcp_server.create_server(manager.config.home, compact=mode == "compact")
        async def invoke(name, **params):
            response = await server.call_tool(name, params)
            assert not response.is_error, str(response.content)[:500]
            return json.loads(response.content[0].text)
        result = await invoke("verify_run", project=project, request_id=mode)
        recovered = await invoke("verify_resume", request_id=mode)
    assert result == recovered and result["verdict"] == "pass"
    assert manager.workflows.runner.list()["total"] == 1


@pytest.mark.parametrize("marker", ["personal", "state_database", "configured"])
async def test_project_init_does_not_inherit_manager_state(tmp_path, monkeypatch, marker):
    parent = tmp_path / "user"
    state = parent / ".remote-mng"
    state.mkdir(parents=True)
    if marker == "personal":
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: parent))
    elif marker == "state_database":
        (state / "state.sqlite3").write_bytes(b"")
    else:
        monkeypatch.setenv("RMG_HOME", str(state))
    before = set(state.iterdir())
    project = parent / "scratch" / "empty-project"
    project.mkdir(parents=True)
    monkeypatch.chdir(project)
    assert board.project_root() == str(project)
    await board.save_recipe(None, None, "smoke", definition=definition())
    assert (project / ".remote-mng/smoke.json").is_file()
    assert set(state.iterdir()) == before
    nested = project / "src"
    nested.mkdir()
    monkeypatch.chdir(nested)
    assert board.project_root() == str(project)
    monkeypatch.chdir(parent)
    with pytest.raises(RemoteError, match="--project"):
        board.project_root()
    assert board.project_root(project) == str(project)


def test_project_skill_marks_a_checkout_without_git(tmp_path, monkeypatch):
    repo = tmp_path / "tools" / "board"
    skill = repo / ".claude/skills/remote-mng/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("fixture", encoding="utf-8")
    (tmp_path / ".remote-mng").mkdir()
    (repo / "driver").mkdir()
    monkeypatch.chdir(repo / "driver")
    assert board.project_root() == str(repo)

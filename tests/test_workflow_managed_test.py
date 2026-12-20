"""Exercise workflow test steps against the actual SSH / Telnet test simulator."""
import asyncio
import hashlib

import pytest

from remote_mng.config import atomic_json
from remote_mng.core import REQUEST_SOURCE
from remote_mng.errors import RemoteError
from remote_mng.workflow_definition import validate_definition
from remote_mng.workflow_testing import test_result as verdict_step
from test_testing_journeys import lab, wait_for  # noqa: F401
from test_workflow_places import DEV, LAB, place
from test_workflow_runner import DEVICE, definition, step, wait_run


def workflow(*prefix, outcome="pass", parameters=None, roles=()):
    test = step("check", "test", role="board", test="sim-prbs", needs=[prefix[-1]["id"]] if prefix else [],
                parameters=parameters if parameters is not None else {"duration": .08, "outcome": outcome})
    summary = step("summary", "report", "验证记录 {{steps.check.output}}", needs=["check"])
    return {**definition(*prefix, test, summary, roles=[*roles, DEVICE]), "version": 2}


async def save(manager, doc, board="sim-ssh", **bindings):
    stored = await manager.dispatch("workflow.save", {"definition": doc})
    saved = await manager.dispatch("workflow.bind", {
        "id": stored["id"], "revision": stored["revision"], "bindings": {"board": board, **bindings},
    })
    return {"id": saved["id"], "revision": saved["revision"]}


async def submit(manager, binding, request="reviewed"):
    preview = await manager.dispatch("workflow.preflight", binding)
    args = {**binding, "review_token": preview["review_token"], "request_id": request}
    run = await manager.dispatch("workflow.run", args)
    assert (await manager.dispatch("workflow.run", args))["id"] == run["id"]
    return run["id"]


@pytest.mark.parametrize(("board", "outcome"), [("sim-ssh", "pass"), ("sim-telnet", "fail")])
async def test_build_deploy_verify(lab, tmp_path, board, outcome):  # noqa: F811
    manager, simulator, _ = lab
    dev, staging = tmp_path / "compiler", tmp_path / "stage"
    payload = b"fixture"

    def build(command):
        (dev / "ctp.pkg").write_bytes(payload)
        return 0 if command == "build" else 2

    def deploy(command):
        assert "/ctp.pkg" in command
        return 0 if (staging / "ctp.pkg").read_bytes() == payload else 3

    async with place(manager, "compile", dev, build) as builds, place(manager, "stage", staging, deploy) as deployments:
        doc = workflow(
            step("build", "remote", "build", role="dev", produces="/ctp.pkg"),
            step("send", "transfer", role="lab", from_role="dev", needs=["build"],
                 source="{{steps.build.output}}", destination_dir="/"),
            step("load", "remote", "deploy {{steps.send.output}}", role="lab", needs=["send"]),
            outcome=outcome, roles=[DEV, LAB],
        )
        binding = await save(manager, doc, board, dev="compile", lab="stage")
        preview = await manager.dispatch("workflow.preflight", binding)
        assert preview["steps"][3]["test_preview"]["parameters"]["outcome"] == outcome
        assert not builds and not deployments and not simulator.starts
        rid = await submit(manager, binding)
        run = await wait_run(manager.workflows.runner, rid)
        assert run["state"] == ("succeeded" if outcome == "pass" else "failed"), run
        assert len(deployments) == 1 and builds == ["build"]
        assert run["steps"][1]["evidence"]["sha256"] == hashlib.sha256(payload).hexdigest()
        check, report = run["steps"][-2:]
        test_id = check["resource"]["test_run_id"]
        assert simulator.starts == [test_id]
        assert check["evidence"]["verdict"] == outcome
        assert [e["event"] for e in check["evidence"]["events"]] == ["started", outcome]
        assert "RESULT old-run PASS" in (await manager.dispatch("test.logs", {"id": test_id}))["data"]
        assert check["resource"]["target"] == board
        assert (await manager.dispatch("test.report", {"id": test_id}))["verdict"] == outcome
        if outcome == "pass":
            assert report["output"] == f"验证记录 {test_id}"
        else:
            assert report["state"] == "skipped" and "未通过" in check["diagnostic"]["reason"]
            assert "retryable_step" not in run


async def test_require_current_definition_and_valid_parameters_before_any_dispatch(lab):  # noqa: F811
    manager, simulator, _ = lab
    bad = await save(manager, {**workflow(parameters={"duration": -1}), "name": "错误参数"})
    with pytest.raises(RemoteError) as rejected:
        await manager.dispatch("workflow.preflight", bad)
    assert rejected.value.details["business_input"] == "not_sent"
    assert rejected.value.details["step_id"] == "check"
    blocked = await save(manager, {**workflow(step("bad", "remote", "do not run")), "name": "受限设备"})
    with pytest.raises(RemoteError) as denied:
        await manager.dispatch("workflow.preflight", blocked)
    assert denied.value.code == "test_managed_target"
    binding = await save(manager, workflow())
    with pytest.raises(RemoteError) as refused:
        await manager.dispatch("workflow.run", {**binding, "request_id": "missing-token"})
    assert refused.value.code == "workflow_review_required"
    preview = await manager.dispatch("workflow.preflight", binding)
    config = manager.config.read()
    config["testing"]["definitions"]["sim-prbs"]["parser_version"] = "2"
    atomic_json(manager.config.path, config)
    with pytest.raises(RemoteError) as changed:
        await manager.dispatch("workflow.run", {**binding, "request_id": "stale", "review_token": preview["review_token"]})
    assert changed.value.code == "workflow_review_changed"
    assert not simulator.starts


@pytest.mark.parametrize("parameter", [{"outcome": ["fail"]}, {"run_id": "forged"}, {"param": "a\nb"}, None, 1])
def test_reject_unsafe_test_parameters(parameter):
    doc = workflow()
    doc["steps"][0]["parameters"] = parameter
    with pytest.raises(RemoteError):
        validate_definition(doc)


async def test_late_evidence_can_only_continue_the_original_unstarted_suffix(lab):  # noqa: F811
    manager, simulator, _ = lab
    binding = await save(manager, workflow(outcome="drop"))
    rid = await submit(manager, binding)
    runner = manager.workflows.runner
    run = await wait_run(runner, rid)
    check, report = run["steps"]
    test_id = check["resource"]["test_run_id"]
    assert run["state"] == "unknown" and check["state"] == "unknown" and report["state"] == "skipped"
    assert check["evidence"]["verdict"] == "unknown" and not check.get("can_apply_test_result")
    assert manager.testing.get(test_id)["resource_held"]
    apply = {"run_id": rid, "step_id": "check", "test_run_id": test_id}
    with pytest.raises(RemoteError):
        await manager.dispatch("workflow.approve", apply)
    await asyncio.sleep(.15)
    await manager.dispatch("test.reconcile", {"id": test_id})
    await wait_for(manager, test_id, {"completed"})
    latest = await manager.dispatch("workflow.status", {"run_id": rid})
    assert latest["state"] == "unknown" and latest["steps"][0]["can_apply_test_result"]
    assert latest["steps"][0]["test_receipt"]["verdict"] == "pass"
    assert latest["steps"][1]["state"] == "skipped"
    with pytest.raises(RemoteError):
        await manager.dispatch("workflow.approve", {**apply, "test_run_id": "wrong"})
    await asyncio.gather(*(manager.dispatch("workflow.approve", apply) for _ in range(2)))
    resumed = await wait_run(runner, rid)
    assert resumed["state"] == "succeeded" and resumed["steps"][1]["output"] == f"验证记录 {test_id}"
    assert (await manager.dispatch("workflow.approve", apply))["state"] == "succeeded"
    assert simulator.starts == [test_id]


@pytest.mark.parametrize("event", ["no_start", "incomplete", "no_verdict", "no_prompt", "reversed", "truncated", "parser"])
def test_a_partial_receipt_never_approves_a_workflow(event):
    line = {"stream": "normalized", "parser_version": "1", "sha256": "b" * 64}
    events = [{**line, "event": "started", "start": 0, "end": 2}, {**line, "event": "pass", "start": 2, "end": 8}]
    receipt = {"id": "original", "test": "sim-prbs", "definition_version": "abc", "validation": "simulator",
               "parser_version": "1", "resource_held": False, "device_started": True, "log_incomplete": False,
               "log_sizes": {"normalized": 8},
               "verdict": "pass", "state": "completed", "evidence": events}
    assert verdict_step(receipt)["state"] == "succeeded"
    if event == "no_start":
        events.pop(0)
    elif event == "incomplete":
        receipt["log_incomplete"] = True
    elif event == "no_verdict":
        events.pop()
    elif event == "no_prompt":
        receipt["state"] = "needs_attention"
    elif event == "reversed":
        events[-1]["start"] = 1
    elif event == "truncated":
        receipt["log_sizes"]["normalized"] = 7
    elif event == "parser":
        events[-1]["parser_version"] = "stale"
    result = verdict_step(receipt)
    assert result["state"] == "unknown" and result["evidence"]["verdict"] == "unknown"


async def test_old_pass_and_manual_release_are_not_current_run_evidence(lab):  # noqa: F811
    manager, simulator, _ = lab
    config = manager.config.read()
    config["testing"]["definitions"]["sim-prbs"]["timeout_seconds"] = .2
    atomic_json(manager.config.path, config)
    rid = await submit(manager, await save(manager, workflow(outcome="silent")))
    run = await wait_run(manager.workflows.runner, rid)
    tid = run["steps"][0]["resource"]["test_run_id"]
    assert run["state"] == "unknown" and run["steps"][1]["state"] == "skipped"
    assert "RESULT old-run PASS" in (await manager.dispatch("test.logs", {"id": tid}))["data"]
    assert manager.testing.get(tid)["resource_held"]
    token = REQUEST_SOURCE.set("developer_console")
    try:
        await manager.dispatch("test.resolve", {"id": tid, "note": "模拟器无新结论", "confirm": True})
    finally:
        REQUEST_SOURCE.reset(token)
    observed = await manager.dispatch("workflow.status", {"run_id": rid})
    assert not manager.testing.get(tid)["resource_held"]
    assert observed["state"] == "unknown" and not observed["steps"][0].get("can_apply_test_result")
    with pytest.raises(RemoteError):
        await manager.dispatch("workflow.approve", {"run_id": rid, "step_id": "check", "test_run_id": tid})
    assert simulator.starts == [tid]


async def test_reject_changed_rule_after_build_approval(lab):  # noqa: F811
    manager, simulator, _ = lab
    rid = await submit(manager, await save(manager, workflow(step("ready", "confirm", "准备好了？"))))
    runner = manager.workflows.runner
    await wait_run(runner, rid, {"waiting"})
    config = manager.config.read()
    config["testing"]["definitions"]["sim-prbs"]["parser_version"] = "changed-after-start"
    atomic_json(manager.config.path, config)
    await manager.dispatch("workflow.approve", {"run_id": rid, "step_id": "ready"})
    run = await wait_run(runner, rid)
    assert run["state"] == "failed" and run["steps"][1]["error"]["code"] == "config_conflict"
    assert not simulator.starts


async def test_skipped_verification_does_not_claim_business_success(lab):  # noqa: F811
    manager, simulator, _ = lab
    doc = workflow(step("prepare", "report", "ok"), step("failed", "report", "fail", needs=["prepare"], when="failure"))
    run = await wait_run(manager.workflows.runner, await submit(manager, await save(manager, doc)))
    assert run["state"] == "partial" and run["steps"][2]["state"] == "skipped"
    assert not simulator.starts


async def test_earlier_test_with_same_request_and_arguments_cannot_approve_a_new_step(lab):  # noqa: F811
    manager, simulator, _ = lab
    runner = manager.workflows.runner
    binding = await save(manager, workflow(step("ready", "confirm", "核对设备")))
    rid = await submit(manager, binding)
    await wait_run(runner, rid, {"waiting"})
    request = hashlib.sha256(f"{rid}/check".encode()).hexdigest()[:32]
    args = (await manager.dispatch("workflow.preflight", binding))["steps"][1]["test_preview"]["parameters"]
    earlier = await manager.dispatch("test.run", {
        "target": "sim-ssh", "test": "sim-prbs", "parameters": args, "request_id": request,
    })
    assert (await wait_for(manager, earlier["id"], {"completed"}))["verdict"] == "pass"
    await manager.dispatch("workflow.approve", {"run_id": rid, "step_id": "ready"})
    run = await wait_run(runner, rid)
    check = run["steps"][1]
    assert run["state"] == "unknown" and run["steps"][2]["state"] == "skipped"
    assert "test_run_id" not in check["resource"] and not check.get("can_apply_test_result")
    assert check["error"]["code"] == "workflow_test_mismatch"
    assert simulator.starts == [earlier["id"]]


async def test_workflow_respects_existing_test_device_lock_and_follows_queue(lab):  # noqa: F811
    manager, simulator, _ = lab
    current = await manager.dispatch("test.run", {
        "target": "sim-ssh", "test": "sim-prbs", "parameters": {"duration": .08, "outcome": "drop"},
        "request_id": "earlier",
    })
    first = current["id"]
    await wait_for(manager, first, {"needs_attention"})
    binding = await save(manager, workflow(), "sim-telnet")
    preview = await manager.dispatch("workflow.preflight", binding)
    assert preview["steps"][0]["test_preview"]["blocked_by"] == [first]
    rid = await submit(manager, binding)
    runner = manager.workflows.runner
    async with asyncio.timeout(4):
        while True:
            resource = runner.get(rid)["steps"][0].get("resource", {})
            if resource.get("test_state") == "queued":
                break
            await asyncio.sleep(.02)
    assert resource["blocked_by"] == [first] and simulator.starts == [first]
    await asyncio.sleep(.15)
    await manager.dispatch("test.reconcile", {"id": first})
    await wait_for(manager, first, {"completed"})
    run = await wait_run(runner, rid)
    assert run["state"] == "succeeded" and simulator.starts == [first, resource["test_run_id"]]
    assert not run["steps"][0]["resource"]["blocked_by"]
    updated = await manager.dispatch("workflow.preflight", binding)
    assert not updated["steps"][0]["test_preview"]["blocked_by"]
    assert updated["review_token"] == preview["review_token"]

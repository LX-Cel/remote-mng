"""Bridge a workflow step to the managed test queue without issuing terminal input."""
from __future__ import annotations

import asyncio
import re

from .errors import RemoteError


def preview_test(manager, target, spec):
    try:
        preview = manager.testing.preflight(target, spec["test"], spec.get("parameters"))
    except RemoteError as exc:
        if exc.code == "test_not_configured":
            raise RemoteError(exc.code, f"设备 {target} 未配置交互测试 {spec['test']}，请重新选择设备和测试。",
                              {"field": "test"}) from exc
        if exc.code == "invalid_test_parameters":
            raise RemoteError(exc.code, f"请核对 {spec['test']} 的参数。{exc.message}", {"field": "test"}) from exc
        raise
    blockers = list(preview["blockers"])
    if preview["control"]["paused"]:
        blockers.append("paused")
    if blockers:
        cause = {"paused": "测试队列已暂停，请先核实暂停原因。",
                 "archive_space": "本地测试存档空间不足。",
                 "target_not_allowed": "请改选此测试允许的设备。",
                 "definition_unverified": "请先验证测试定义。",
                 "disabled": "设备或测试定义已停用。"}.get(blockers[0], "请检查测试定义和队列。")
        raise RemoteError("test_not_allowed", f"设备 {target} 无法运行测试 {spec['test']}。{cause}",
                          {"field": "test", "blockers": blockers})
    # Dynamic queue occupancy may change after review. The immutable revision
    # also pins the device profile, parser and all defaults until dispatch.
    return {key: preview[key] for key in (
        "test", "parameters", "command_preview", "revision", "binding_revision", "definition_version",
        "validation", "resources", "blocked_by",
    )}


def complete_verdict(run):
    """Require the managed parser's start and terminal receipts, in this archive and in order."""
    events = run.get("evidence")
    if (not run.get("device_started") or run.get("log_incomplete", True) or run.get("resource_held", True)
            or not isinstance(events, list) or len(events) != 2):
        return False
    end = 0
    for proof, expected in zip(events, ("started", run["verdict"]), strict=True):
        if (not isinstance(proof, dict) or proof.get("event") != expected or proof.get("stream") != "normalized"
                or not run.get("parser_version") or proof.get("parser_version") != run["parser_version"]
                or not re.fullmatch("[a-f0-9]{64}", str(proof.get("sha256", "")))
                or type(proof.get("start")) is not int or type(proof.get("end")) is not int
                or not end <= proof["start"] < proof["end"]):
            return False
        end = proof["end"]
    size = run.get("log_sizes", {}).get("normalized")
    return type(size) is int and end <= size


def test_result(run):
    verdict = run["verdict"]
    events = run.get("evidence", [])
    evidence = {
        "test": run["test"], "test_state": run["state"], "verdict": verdict,
        "definition_version": run["definition_version"], "reason": run.get("reason"),
        "log_incomplete": run.get("log_incomplete", False), "validation": run["validation"],
        "events": events,
    }
    state = "unknown"
    if run["state"] == "completed" and verdict in {"pass", "fail"} and complete_verdict(run):
        evidence["verdict_confirmed"] = True
        state = "succeeded" if verdict == "pass" else "failed"
    elif run["state"] in {"cancelled", "rejected"}:
        state = "failed"
    elif verdict in {"pass", "fail"}:
        # A partial verdict (e.g. the interactive frontend never returned)
        # is not approval to advance the workflow.
        evidence["verdict"] = "unknown"
    return {"state": state, "output": run["id"], "evidence": evidence}


def original_test(manager, context, spec, step):
    """Read the exact dispatch receipt, including a crash before saving its ID."""
    resource = step.get("resource") or {}
    target = context["bindings"][spec["role"]]
    preview = context["tests"][spec["id"]]
    if resource.get("target") != target or not resource.get("request_id"):
        return None
    try:
        run = manager.testing.get_request(target, resource["request_id"])
    except RemoteError:
        return None
    if (run["id"] != resource.get("test_run_id", run["id"]) or run.get("target") != target
            or run.get("request_id") != resource["request_id"] or run["created_at"] < step["started_at"]
            or run.get("target_generation") != context["devices"][spec["role"]]["target_generation"]
            or any(run[k] != preview[k] for k in ("test", "parameters", "definition_version", "resources"))):
        return None
    return run


async def execute_test(executor, spec, record, target):
    preview = executor.context["tests"][spec["id"]]
    manager = executor.manager
    try:
        run = manager.testing.submit(target, spec["test"], preview["parameters"],
                                     record["resource"]["request_id"], expected_revision=preview["revision"])
    except RemoteError as exc:
        # A rejected submission may be retried as a new action only after review.
        if exc.code in {"test_not_allowed", "test_queue_full", "config_conflict"}:
            raise RemoteError(exc.code, "测试配置、队列或设备状态已变化，请重新核对。", {
                "business_input": "not_sent", "field": "test",
            }) from exc
        raise
    original = original_test(manager, executor.context, spec, record)
    if not original or original["id"] != run["id"]:
        raise RemoteError("workflow_test_mismatch", "无法核对本次测试的身份和规则，请查看原测试记录。")
    executor._mark(record, test_run_id=run["id"])
    while run["state"] in {"queued", "running"}:
        if (record["resource"].get("test_state") != run["state"]
                or record["resource"].get("blocked_by") != run.get("blocked_by", [])):
            executor._mark(record, test_state=run["state"], blocked_by=run.get("blocked_by", []))
        if executor.run.get("stop_requested"):
            # Stopping a workflow is not permission to cancel an already submitted test.
            return {**test_result(run), "reason": "test_still_active"}
        await asyncio.sleep(0.25)
        run = manager.testing.get(run["id"])
    executor._mark(record, test_state=run["state"], blocked_by=[])
    return test_result(run)

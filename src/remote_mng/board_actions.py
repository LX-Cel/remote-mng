"""Shared CLI and MCP projections. Waiting and recovery never start remote work."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import tempfile
import uuid

from . import agent_actions
from .identity import INSTALL_NAME
from .board_project import digest, portable, recipe_path, reject
from .errors import RemoteError
from .runtime import management_home
from .workflow_package import workspace_path


def project_root(project=None):
    if project is not None:
        return os.path.abspath(os.path.expanduser(project))
    current = Path.cwd()
    home = Path.home()
    state = management_home().expanduser().absolute()
    for directory in (current, *current.parents):
        marker = directory / ".remote-mng"
        # A manager's data directory and the repository recipe directory
        # share a name. A nested checkout may also run with an isolated HOME.
        # Never inherit a personal state directory as an implicit project.
        if directory == home or marker == state or (marker / "state.sqlite3").is_file():
            if directory == current and marker.is_dir():
                reject("project_required", "当前位置是个人状态目录的上级，请用 --project 指定项目目录。")
            break
        if marker.is_dir() or (directory / ".git").exists():
            return str(directory)
        if (directory / ".claude" / "skills" / INSTALL_NAME / "SKILL.md").is_file():
            return str(directory)
    return str(current)


def selection(project=None, suite=None, target=None, artifact=None, workflow=None, environment=None, mode="verify"):
    if workflow is not None and project is not None:
        reject("invalid_params", "工作流与项目不能同时指定。")
    values = {"project": None if workflow else project_root(project), "suite": suite, "target": target,
              "artifact": artifact, "workflow": workflow, "environment": environment, "mode": mode}
    return {k: v for k, v in values.items() if v is not None}


def _publish(destination, document):
    from .file_transfer import publish_local
    path = Path(destination).expanduser().absolute()
    workspace_path(str(path.parent))
    if path.is_symlink() or path.exists():
        reject("file_exists", "文件已存在，请使用新名称。")
    data = (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode()
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        tmp.write_bytes(data)
        publish_local(tmp, path, overwrite=False)
    finally:
        tmp.unlink(missing_ok=True)
    return {"output": str(path), "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


async def save_recipe(call, project, suite, *, workflow=None, run_id=None, definition=None):
    from .workflow_definition import validate_definition
    if sum(v is not None for v in (workflow, run_id, definition)) != 1:
        reject("invalid_params", "请选择一个方案来源。")
    path = recipe_path(project_root(project), suite)
    bindings = {}
    if run_id:
        definition = (await call("verify.recipe", {"run_id": run_id}))["definition"]
    elif workflow:
        flow = await call("workflow.get", {"id": workflow})
        definition, bindings = flow["definition"], flow["bindings"]
    validate_definition(definition)
    portable(definition, bindings)
    if definition["version"] != 2:
        reject("invalid_suite", "请选择第二版工作流。")
    path.parent.mkdir(mode=0o700, exist_ok=True)
    receipt = _publish(path, definition)
    return {**receipt, "suite": suite, "recipe_sha256": digest(definition), "requires": definition["requires"],
            "next": "project bind"}


def summarize(receipt, *, full=False):
    if not receipt.get("verification"):
        reject("not_verification", "这是普通工作流，请查看原工作流报告。", next="workflow report")
    timeline = receipt["timeline"]
    tests = [s for s in timeline if s["kind"] == "test"]
    checks = [s for s in timeline if "version_matched" in s]
    transfers = [s for s in timeline if s["kind"] == "transfer"]
    unknown = any(s["state"] == "unknown" for s in timeline)
    mode = receipt.get("verification", {}).get("mode", "verify")
    state = receipt["state"]
    verified = (state == "succeeded" and not unknown and all(s["version_matched"] is True for s in checks)
                and (not transfers or bool(checks)) and all(
                    s.get("verification") == "sha256" and s.get("sha256") and s["state"] == "succeeded"
                    for s in transfers))
    if state in {"running", "waiting"}:
        verdict = "pending"
    elif unknown or state == "unknown":
        verdict = "unknown"
    elif any(s["version_matched"] is False for s in checks) or receipt["test_verdict"] == "fail":
        verdict = "fail"
    elif verified and tests and receipt["test_verdict"] == "pass" and not receipt["tests_skipped"]:
        verdict = "pass"
    elif verified and mode == "deploy" and checks and transfers:
        verdict = "deployed"
    else:
        verdict = "inconclusive"
    result = {k: receipt[k] for k in ("id", "request_id", "state", "workflow_id", "verification",
              "test_verdict", "tests_skipped", "baseline", "wait_timed_out") if k in receipt}
    result["verdict"] = verdict
    fields = ("id", "kind", "role", "state", "started_at", "finished_at", "exit_code", "operation_id", "upload_operation_id",
              "download_operation_id", "test_run_id", "job_id", "session_id", "sha256", "verification",
              "bytes", "version_id", "expected_version", "version_matched", "test", "verdict",
              "log_incomplete", "definition_version", "decision", "late_verdict", "retries")
    result["evidence"] = [{k: step[k] for k in fields if k in step} for step in timeline]
    result["devices"] = {n["key"]: n["target"] for n in receipt["nodes"] if "target" in n}
    issue = next((s for s in timeline if s["state"] == "unknown"), None)
    issue = issue or next((s for s in timeline if s["state"] in {"waiting", "failed"}), None)
    if issue:
        diagnosis = issue.get("diagnostic", {})
        result["issue"] = {k: issue[k] for k in ("id", "kind", "state", "role", "request_id") if k in issue}
        result["issue"].update({k: diagnosis[k] for k in ("reason", "stage", "logs") if k in diagnosis})
        if issue.get("version_matched") is False:
            result["issue"]["code"] = "running_version_mismatch"
        if issue.get("next"):
            result["next"] = "workflow " + issue["next"]
    if state == "running" or unknown:
        result["next"] = "verify resume"
    if verdict in {"fail", "inconclusive", "unknown"}:
        result["do_not_replay"] = True
    if full:
        result.update(timeline=timeline, nodes=receipt["nodes"], changes=receipt["changes"])
    elif receipt["changes"]:
        result["changed"] = sorted(set(item["field"] for item in receipt["changes"]))
    return result


async def observe(call, run_id=None, *, request_id=None, wait=0, baseline=None, full=False):
    if bool(run_id) == bool(request_id):
        reject("invalid_params", "请提供原运行编号或原请求编号。")
    if request_id:
        original = await call("verify.lookup", {"request_id": request_id})
        if "children" in original:
            return await _batch_report(call, original, wait)
        run_id = original["id"]
    receipt = await agent_actions.workflow_report(call, run_id, baseline, wait)
    result = summarize(receipt, full=full)
    if receipt["state"] in {"waiting", "unknown", "failed", "partial"}:
        status = await call("workflow.status", {"run_id": run_id})
        if status.get("retryable_step"):
            result["retryable_step"] = status["retryable_step"]
        for step in status["steps"]:
            if step.get("can_apply_test_result"):
                result["available_test_result"] = {"step_id": step["id"],
                                                   "test_run_id": step["resource"]["test_run_id"]}
                result["next"] = "workflow approve --test-run-id"
            if step.get("conflict") and step["state"] == "waiting":
                result["conflict_id"] = step["conflict"]["id"]
    return result


async def execute(call, options, request_id=None, wait=60, review_token=None):
    agent_actions._seconds(wait, 86400)
    if request_id is None:
        request_id = uuid.uuid4().hex
    try:
        result = await call("verify.start", {"selection": options, "request_id": request_id,
                                             "review_token": review_token})
        return await observe(call, result["id"], wait=wait)
    except RemoteError as exc:
        details = {"request_id": request_id, **exc.details}
        if details.get("business_input") != "not_sent":
            details.setdefault("next", "verify resume --request-id")
        raise RemoteError(exc.code, exc.message, details) from exc


async def batch(call, project, suite, targets, *, artifact=None, request_id=None, wait=60,
                review_token=None, preview=False):
    """The manager owns the batch, including after a short-lived Agent exits."""
    agent_actions._seconds(wait, 86400)
    if (not isinstance(targets, list) or not 2 <= len(targets) <= 32 or not all(isinstance(t, str) for t in targets)
            or len(set(targets)) != len(targets)):
        reject("invalid_params", "请指定 2 到 32 个不同的板卡。")
    request_id = uuid.uuid4().hex if request_id is None else request_id
    selections = [selection(project, suite, target, artifact) for target in targets]
    try:
        if preview:
            return await call("verify.batch.preview", {"selections": selections})
        receipt = await call("verify.batch", {"selections": selections, "request_id": request_id,
                                              **({"review_token": review_token} if review_token is not None else {})})
        return await _batch_report(call, receipt, wait)
    except RemoteError as exc:
        raise RemoteError(exc.code, exc.message, {"request_id": request_id, **exc.details}) from exc


async def _batch_report(call, receipt, wait):
    agent_actions._seconds(wait, 86400)
    request_id = receipt["request_id"]
    deadline = asyncio.get_running_loop().time() + wait
    while receipt["state"] == "running" and wait:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            break
        await asyncio.sleep(min(remaining, .35))
        receipt = await call("verify.lookup", {"request_id": request_id})
    runs, pending = [], []
    for child in receipt["children"]:
        if not child["submitted"]:
            pending.append(child["target"])
        elif "id" in child:
            runs.append({"target": child["target"], **await observe(call, child["id"])})
        else:
            runs.append({**{k: child[k] for k in ("target", "request_id", "error") if k in child},
                         "verdict": "unknown"})
    state = receipt["state"]
    if state == "waiting" and runs and runs[-1].get("state") != "waiting" and wait:
        # The confirmation returned just before the batch driver woke up.
        await asyncio.sleep(0)
        current = await call("verify.lookup", {"request_id": request_id})
        if current["state"] != state:
            return await _batch_report(call, current, max(0, deadline - asyncio.get_running_loop().time()))
    if state == "finished":
        state = "succeeded" if all(r["verdict"] == "pass" for r in runs) else "failed"
    return {"request_id": request_id, "state": state, "runs": runs, "not_started": pending,
            **({"wait_timed_out": True} if state == "running" and wait else {}),
            "comparison": [{"target": r["target"], "verdict": r["verdict"],
                            "versions": [s["version_id"] for s in r.get("evidence", [])
                                         if "version_matched" in s and "version_id" in s],
                            "packages": [s["sha256"] for s in r.get("evidence", [])
                                         if s["kind"] == "transfer" and "sha256" in s]} for r in runs]}


async def export(call, run_id, output):
    result = await observe(call, run_id, full=True)
    # Diagnostic excerpts may contain arbitrary device output. Only share the
    # structured evidence and locators, never include command or stream text.
    result.pop("timeline", None)
    if result.get("issue"):
        result["issue"].pop("reason", None)
    return {**_publish(output, result), "id": run_id}

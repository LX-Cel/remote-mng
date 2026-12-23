"""Re-use reviewed local evidence. None of these reads opens a device or submits a run."""
from __future__ import annotations

import asyncio
import math
import re
import time
from pathlib import Path, PurePosixPath

from .errors import RemoteError
from .workflow_definition import validate_definition
from .workflow_testing import complete_verdict


_SENSITIVE = re.compile(
    r"(?i)\[redacted\]|\{\{|\}\}|[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]"
    r"|(?:password|passwd|passphrase|token|secret|authorization|api[_-]?key|private[_-]?key)"
    r"|(?:^|\s)(?:-p\S+|--?password|-u\s*\S+:|--user[= ]\S+:|--cookie\b|-b\s*\S+=)|://[^ /]+@|BEGIN [A-Z ]*PRIVATE"
    r"|\b(?:cookie|set-cookie)\s*:|(?:^|\s)[a-z0-9_]*(?:auth|pwd|cred|key|session)[a-z0-9_]*="
    r"|(?:^|\s)(?:Bearer |Basic )\S+|(?:^|\W)(?:sk-|gh[pousr]_|github_pat_)[A-Za-z0-9_-]{12,}"
)


def _safe(value):
    return isinstance(value, str) and value.strip() and not _SENSITIVE.search(value)


def _reject(reason):
    raise RemoteError("draft_not_reusable", reason, {"business_input": "not_sent"})


def _command(item):
    text = item.get("command")
    if (not _safe(text) or item.get("sensitive") or item.get("command_truncated")
            or item.get("requires_environment") or item.get("state") != "succeeded"):
        _reject("仅可复用完整、无敏感内容、无需额外环境变量的成功单行命令。")
    if re.search(r"(?:^|\s)-p\s+", text) and not re.fullmatch(r"mkdir\s+-p\s+[\w./-]+", text):
        _reject("命令中的 -p 参数可能包含登录信息，请手动核对。")
    if item["kind"] == "session_exec":
        observation = item.get("observation") or {}
        if (item.get("outcome") != "shell_command_completed" or item.get("exit_code") != 0
                or observation.get("exit_code") != 0 or observation.get("truncated") or observation.get("gap")):
            _reject("所选终端命令缺少完整的退出或输出记录。")
    elif (item.get("result") or {}).get("exit_code") != 0:
        _reject("所选命令缺少成功退出记录。")
    # Keep the original single command intact, including on restricted SSH command channels.
    step = {"kind": "remote", "action": text}
    if item.get("cwd"):
        if not _safe(item["cwd"]):
            _reject("工作目录需要重新确认。")
        step["cwd"] = item["cwd"]
    return step


def _original(manager, rid):
    try:
        item = manager.store.get(rid)
    except RemoteError as exc:
        if exc.code != "not_found":
            raise
        item = {"kind": "test_run"}
    if item["kind"] == "test_run":
        # The activity index stores a summary without the original parser evidence.
        return {**manager.testing.get(rid), "kind": "test_run"}
    return item


def _linked_runs(manager, ids):
    # Child operations lose approvals, version checks and artifact dependencies if
    # flattened. Include previous attempts and both sides of a device transfer.
    placeholders = ",".join("?" for _ in ids)
    return dict(manager.store.db.execute(f"""
        SELECT v.value,w.id FROM workflow_runs w, json_tree(w.record,'$.steps') v
        WHERE v.key IN ('operation_id','download_operation_id','upload_operation_id','test_run_id')
          AND v.value IN ({placeholders})""", ids))


def draft(manager, ids, review_only=False):
    """Check a page of history or produce a fresh draft for the selected records."""
    if (not isinstance(ids, list) or not 1 <= len(ids) <= 48 or
            not all(isinstance(i, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,160}", i) for i in ids)
            or len(set(ids)) != len(ids)):
        _reject("请选择 1 到 48 条不同的操作记录。")
    if type(review_only) is not bool:
        _reject("请确认是否仅检查所选记录。")
    linked = _linked_runs(manager, ids)
    if not review_only:
        if linked:
            raise RemoteError("draft_not_reusable", "所选记录来自已有工作流。请打开原工作流，保留审批、版本核验和产物依赖。",
                              {"business_input": "not_sent", "workflow_run_id": next(iter(linked.values()))})
        return _proposal(manager, [_original(manager, rid) for rid in ids])

    # One check per visible page. Do not expose text from rejected records or
    # send cached proposals back for saving. Preview validates the IDs again.
    items, identities = [], {}
    for rid in ids:
        if rid in linked:
            items.append({"id": rid, "reusable": False, "workflow_run_id": linked[rid],
                          "reason": "已包含在工作流中，请从原流程运行。"})
            continue
        try:
            step = _proposal(manager, [_original(manager, rid)], identities)["definition"]["steps"][0]
        except RemoteError as exc:
            reason = exc.message if exc.code == "draft_not_reusable" else "记录或设备已变化，请核对原操作。"
            items.append({"id": rid, "reusable": False, "reason": reason})
        else:
            review = {"id": rid, "reusable": True}
            if step["kind"] == "remote":
                review["preview"] = step["action"][:160] + ("…" if len(step["action"]) > 160 else "")
            items.append(review)
    return {"items": items}


def _looks_like_build(step):
    if step["kind"] != "remote" or re.search(r"(?:^|\s)(?:\w*clean|help|--help|--version|-n)(?:\s|$)", step["action"]):
        return False
    return bool(re.match(r"^\s*(?:\./)?(?:make|ninja|cmake\s+--build|build(?:[-.][\w.-]+)?)(?:\s|$)", step["action"]))


def recent(manager):
    """Suggest adjacent successful actions. Never expose commands or automatically save a group."""
    since = int(time.time()) - 7 * 86400
    page = manager.activity_page(since=since, limit=48)
    rows = [r for r in page["items"] if r["kind"] != "session" and (r.get("created_at") or 0) >= since]
    if not rows:
        return []
    blocked = _linked_runs(manager, [r["id"] for r in rows])
    groups, chain, identities = [], [], {}
    for row in sorted(rows, key=lambda r: r["created_at"]):
        rid = row["id"]
        if (rid in blocked or row["status_group"] != "finished"
                or row["record_kind"] not in {"exec", "session_exec", "transfer", "test_run"}):
            chain = []
            continue
        try:
            item = _original(manager, rid)
            step = _proposal(manager, [item], identities)["definition"]["steps"][0]
        except RemoteError:
            chain = []
            continue
        if chain:
            last, _ = chain[-1]
            start = item.get("source_target") if step["kind"] == "transfer" else item["target"]
            actor, previous_actor = (item.get("created_by") or {}).get("id"), (last.get("created_by") or {}).get("id")
            if (last["target"] != start or item["created_at"] - last["created_at"] > 900
                    or (actor and previous_actor and actor != previous_actor)
                    or (item.get("session_id") and last.get("session_id") and item["session_id"] != last["session_id"])
                    or len(chain) >= 8):
                chain = []
        if not chain:
            groups.append(chain)
        chain.append((item, step))

    result = []
    for group in reversed(groups):
        if len(group) < 2:
            continue
        kinds = {"transfer": "传包", "remote": "命令", "test": "测试"}
        route = [group[0][0].get("source_target"), *(item["target"] for item, _ in group)]
        labels = ["编译" if _looks_like_build(step) else kinds[step["kind"]] for _, step in group]
        route = [name for i, name in enumerate(route) if name and (not i or route[i - 1] != name)]
        result.append({"ids": [item["id"] for item, _ in group], "label": " → ".join(route),
                       "detail": " → ".join(labels), "created_at": group[-1][0]["created_at"]})
        if len(result) >= 3:
            break
    return result


def _relative(path, base):
    if path and base and path.startswith("/") and base.startswith("/"):
        prefix = base.rstrip("/") + "/"
        if path.rstrip("/") == base.rstrip("/"):
            return ""
        if path.startswith(prefix):
            suffix = path[len(prefix):]
            if not re.search(r"[\\:*?]", suffix) and not {"", ".", ".."}.intersection(suffix.split("/")):
                return suffix
    return None


def _proposal(manager, records, identities=None):
    roles, bindings, generations, steps, warnings, review = [], {}, {}, [], [], []
    if identities is None:
        identities = {}

    def device(name, generation):
        if not name or not generation:
            _reject("所选记录缺少设备身份。")
        if name not in identities:
            identities[name] = manager.target_check_binding(name, reconcile=False)["target_generation"]
        if generation != identities[name]:
            _reject("同名设备的身份已变化，请按当前设备重新制作流程。")
        key = next((k for k, v in bindings.items() if v == name), None)
        if key:
            return key
        key = f"device{len(bindings) + 1}"
        roles.append({"kind": "device", "key": key, "label": f"设备 {len(bindings) + 1}"})
        bindings[key], generations[key] = name, generation
        return key

    def workspace():
        if not any(r["kind"] == "workspace" for r in roles):
            roles.append({"kind": "workspace", "key": "project", "label": "本机项目"})
            warnings.append("本机文件只保留文件名，请选择项目目录并核对相对路径。")
        return "project"

    def fields(item):
        kind = item["kind"]
        if kind in {"session_exec", "exec"}:
            if kind == "session_exec":
                warnings.append("工作流在独立 Shell 执行，请核对每步目录和环境变量。")
            elif "requires_environment" not in item:
                warnings.append("旧记录没有保存目录和环境信息，请在编辑器核对后再运行。")
            return _command(item)
        if kind == "test_run":
            params = item.get("parameters", {})
            if (item.get("state") != "completed" or item.get("verdict") != "pass" or not complete_verdict(item)
                    or not all(_safe(k) and _safe(str(v)) for k, v in params.items())):
                _reject("仅可复用有完整通过证据且无敏感参数的测试。")
            return {"kind": "test", "test": item["test"], "parameters": params}
        if kind != "transfer" or item.get("state") != "succeeded":
            _reject("只支持已完成的命令、单文件传输和通过的测试。")
        proof = item.get("result") or {}
        if (proof.get("verification") != "sha256" or proof.get("total_files", 1) != 1
                or not re.fullmatch(r"[0-9a-fA-F]{64}", proof.get("sha256") or "")):
            _reject("只支持已校验的单文件传输。")
        destination = item.get("remote_path")
        if not _safe(destination) or not destination.startswith("/"):
            _reject("目标路径不完整。")
        if item.get("direction") == "relay":
            origin = device(item.get("source_target"), item.get("source_target_generation"))
            path = item.get("source_remote_path")
            if not _safe(path):
                _reject("请重新选择传输来源。")
        else:
            # Never expose the browser cache path or an old absolute local path.
            if item.get("direction") != "upload":
                _reject("下载目的地需要重新选择，无法直接转换为工作流。")
            origin = workspace()
            path = PurePosixPath(destination).name if item.get("source") == "developer_console" else Path(
                item.get("local_path", "")).name
        if not _safe(path) or PurePosixPath(path).name != PurePosixPath(destination).name:
            _reject("文件改过名，请在工作流内手动指定传输路径。")
        warnings.append("传输会读取指定路径的文件。若要确保来自本次构建，请把来源改为构建步骤的产物。")
        return {"kind": "transfer", "from_role": origin, "source": path,
                "destination_dir": str(PurePosixPath(destination).parent), "overwrite": False}

    ordered = sorted(records, key=lambda v: v["created_at"])
    labels = {"remote": "运行命令", "transfer": "传输文件", "test": "交互测试"}
    for item in ordered:
        role = device(item.get("target"), item.get("target_generation"))
        step = fields(item)
        previous = steps[-1] if steps else None
        key = f"step{len(steps) + 1}"
        # These are choices, not proof. In particular SFTP and the terminal
        # can have different roots even when both refer to the same device.
        checks = {"id": item["id"], "step_id": key}
        if step["kind"] == "remote":
            checks["confirm_shell"] = item["kind"] == "session_exec" or "requires_environment" not in item
            checks["received_directories"] = [s["id"] for s in steps
                                              if s["kind"] == "transfer" and s["role"] == role]
            for prior in reversed(steps):
                if prior["role"] != role or prior["kind"] not in {"remote", "transfer"}:
                    continue
                field = "cwd" if prior["kind"] == "remote" else "destination_dir"
                suffix = _relative(step.get("cwd"), prior.get(field))
                if suffix is not None:
                    checks["suggested_directory"] = {"id": prior["id"], "field": field, "suffix": suffix}
                    break
        if step["kind"] == "transfer":
            checks["confirm_local_file"] = step["from_role"] == "project"
            checks["possible_producers"] = [s["id"] for s in steps
                                            if s["kind"] == "remote" and s["role"] == step["from_role"]]
            builds = [s for s in steps if s["id"] in checks["possible_producers"] and _looks_like_build(s)]
            if len(builds) == 1:
                suffix = _relative(step["source"], builds[0].get("cwd"))
                if suffix or not builds[0].get("cwd"):
                    checks["suggested_producer"] = builds[0]["id"]
        review.append(checks)
        steps.append({"id": key, "label": labels[step["kind"]],
                      "role": role, "when": "success", "needs": [previous["id"]] if previous else [], **step})
    name = " → ".join(list(bindings.values())[:3])
    doc = {"format": "remote-mng.workflow", "version": 2, "name": (name[:48] + " · 操作流程"),
           "description": "", "roles": roles, "steps": steps, "requires": []}
    return {"definition": validate_definition(doc), "bindings": bindings, "binding_generations": generations,
            "warnings": list(dict.fromkeys(warnings)), "review": review}


def source_heads(context):
    """Capture a hint only, without running Git, hooks, filters or commands inside a project."""
    heads = {}
    for key in context["workspaces"]:
        root = Path(context["bindings"][key])
        directory = root / ".git"
        try:
            if not directory.is_dir() or directory.resolve() != directory:
                continue
            def read(file):
                if file.resolve() != file or not file.is_file():
                    return ""
                with file.open("rb") as handle:
                    return handle.read(260).decode("ascii").strip()
            head = read(directory / "HEAD")
            if head.startswith("ref: refs/heads/") and re.fullmatch(r"refs/heads/[a-zA-Z0-9./_-]+", head[5:]):
                if ".." in head:
                    continue
                head = read(directory / head[5:])
            if re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", head):
                heads[key] = head
        except (OSError, UnicodeError, RuntimeError):
            continue
    return heads


def snapshot(manager, context, heads):
    nodes = []
    for role in context["definition"]["roles"]:
        key = role["key"]
        node = {"key": key, "label": role["label"], "kind": role["kind"]}
        if key in heads:
            node["head"] = heads[key]
        if key in context["devices"]:
            target = context["bindings"][key]
            node.update(target=target, **context["devices"][key])
            try:
                env = manager.target_environment(target)["environment"]
                node["checked_at"] = env.get("checked_at")
                node["environment"] = {k: env[k]["value"] for k in (
                    "platform", "chip", "os", "os_version", "architecture", "entry"
                ) if env.get(k, {}).get("value") is not None}
                node["sources"] = {k: env[k].get("source", "unknown") for k in node["environment"]}
                node["conflicts"] = env.get("conflicting_fields", [])
                node["previous_observations"] = {k: env[k]["observed_at"] for k in node["environment"]
                                                  if env[k].get("observed_at")}
            except RemoteError:
                node["environment"] = {}
        nodes.append(node)
    return nodes


def _timeline(runner, run, context):
    items = []
    specs = context["definition"]["steps"]
    for number, (step, spec) in enumerate(zip(run["steps"], specs, strict=True), 1):
        facts, resource = step.get("evidence") or {}, step.get("resource") or {}
        entry = {k: step[k] for k in ("id", "kind", "label", "state", "started_at", "finished_at") if k in step}
        entry.update(number=number, role=spec["role"], needs=spec["needs"])
        if spec.get("from_role"):
            entry["from_role"] = spec["from_role"]
        if spec.get("script") in run.get("script_sha256", {}):
            entry["script_sha256"] = run["script_sha256"][spec["script"]]
        if _SENSITIVE.search(entry.get("label", "")):
            entry["label"] = "步骤 " + str(number)
        for key in ("operation_id", "upload_operation_id", "download_operation_id", "session_id",
                    "job_id", "test_run_id", "request_id"):
            if key in resource:
                entry[key] = resource[key]
        for key in ("sha256", "verification", "bytes", "exit_code", "version_id", "expected_version",
                    "version_matched", "test", "verdict", "definition_version", "log_incomplete",
                    "output_truncated", "stderr_truncated", "reason"):
            if key in facts and facts[key] is not None:
                entry[key] = facts[key]
        for key in ("produced_file", "delivered_file"):
            if key in facts:
                entry[key] = facts[key] if facts.get("file_role") in run["target_bindings"] else Path(facts[key]).name
        if (step["kind"] == "test" and entry.get("verdict") in {"pass", "fail"} and
                (not facts.get("verdict_confirmed") or facts.get("log_incomplete") is not False
                 or not entry.get("test_run_id") or facts.get("test_state") != "completed"
                 or [e.get("event") for e in facts.get("events", [])] != ["started", facts["verdict"]])):
            entry["verdict"] = "unknown"
        if step.get("attempts"):
            entry["retries"] = len(step["attempts"])
        if step["kind"] == "test":
            entry.setdefault("test", spec["test"])
            preview = context.get("tests", {}).get(step["id"], {})
            if preview.get("definition_version"):
                entry.setdefault("definition_version", preview["definition_version"])
        if step.get("result_applied_at"):
            entry["late_verdict"] = True
        if step.get("conflict_resolution"):
            entry["decision"] = step["conflict_resolution"].get("decision")
        if step["state"] == "waiting":
            entry["next"] = ("resolve-conflict" if step.get("conflict") else
                             "approve" if step["kind"] == "confirm" else "select-file")
        if step["state"] in ("failed", "unknown"):
            diagnostic = runner._diagnose(run, step, spec, number)
            entry["diagnostic"] = {k: diagnostic[k] for k in ("stage", "reason", "logs", "excerpt", "exit_code")
                                   if k in diagnostic}
            for field in ("reason", "excerpt"):
                if _SENSITIVE.search(str(diagnostic.get(field, "")).replace("\n", " ").replace("\r", " ")):
                    entry["diagnostic"].pop(field, None)
        items.append(entry)
    return sorted(items, key=lambda row: (row.get("started_at") or float("inf"), row["number"]))


def _changes(previous, current, fields, key):
    old = {r[key]: r for r in previous}
    new = {r[key]: r for r in current}
    for name in dict.fromkeys([*old, *new]):
        if name not in new or name not in old:
            yield {"id": name, "field": "membership", "before": name in old, "after": name in new}
            continue
        for field in fields:
            before, after = old[name].get(field), new[name].get(field)
            if before != after:
                yield {"id": name, "field": field, "before": before, "after": after}


def _private_changes(previous, current):
    """Report that settings changed without publishing paths, parameters or commands."""
    for key in current["workspaces"]:
        if key in previous["workspaces"] and previous["bindings"][key] != current["bindings"][key]:
            yield {"id": key, "field": "workspace", "changed": True}
    before = {s["id"]: s for s in previous["definition"]["steps"]}
    for step in current["definition"]["steps"]:
        prior = before.get(step["id"])
        if prior:
            for key in ("action", "script", "parameters", "cwd", "source", "destination_dir", "destination",
                        "needs", "when", "capture_version", "verify_version_from", "produces", "artifact",
                        "overwrite", "timeout", "command_mode", "expect"):
                if step.get(key) != prior.get(key):
                    yield {"id": step["id"], "field": key, "changed": True}


async def observe(manager, run_id, baseline=None, wait=0):
    """A caller can stop waiting without cancelling the original workflow."""
    if (not isinstance(run_id, str) or type(wait) not in (int, float)
            or not 0 <= wait <= 20 or not math.isfinite(wait)):
        raise RemoteError("invalid_params", "请提供运行编号，单次等待不能超过 20 秒。")
    driver = manager.workflows.runner.drivers.get(run_id)
    if driver and wait:
        await asyncio.wait({driver}, timeout=wait)
    result = report(manager, run_id, baseline)
    if wait and result["state"] == "running":
        result["wait_timed_out"] = True
    return result


def report(manager, run_id, baseline=None):
    """Compare persisted evidence, never the devices' current state."""
    if not isinstance(run_id, str) or (baseline is not None and not isinstance(baseline, str)):
        raise RemoteError("invalid_params", "请提供运行编号。")
    runner = manager.workflows.runner
    run, context, _ = runner._record(run_id)
    series = context.get("verification", {}).get("series")
    if baseline is None and series:
        row = runner.db.execute(
            """SELECT id FROM workflow_runs WHERE json_extract(context,'$.verification.series')=?
               AND state='succeeded' AND created_at<? AND updated_at<=?
               ORDER BY (json_extract(context,'$.verification.target')=?) DESC, created_at DESC,id DESC LIMIT 1""",
            (series, run["created_at"], run["created_at"], context["verification"]["target"])).fetchone()
        if row:
            baseline = row[0]
    elif baseline is None:
        row = runner.db.execute(
            """SELECT id FROM workflow_runs WHERE workflow_id=? AND state='succeeded'
               AND created_at<? AND updated_at<=? ORDER BY created_at DESC,id DESC LIMIT 1""",
            (run["workflow_id"], run["created_at"], run["created_at"])).fetchone()
        if row:
            baseline = row[0]
    timeline = _timeline(runner, run, context)
    nodes = run.get("nodes", [])
    changes = []
    old = {}
    if baseline:
        old, previous, _ = runner._record(baseline)
        same_series = series and series == previous.get("verification", {}).get("series")
        if (old["workflow_id"] != run["workflow_id"] and not same_series) or baseline == run_id:
            raise RemoteError("invalid_baseline", "请选择同一个工作流的另一次运行。")
        if same_series and previous["verification"]["recipe_sha256"] != context["verification"]["recipe_sha256"]:
            changes.append({"id": "project", "field": "recipe_sha256", "before": previous["verification"]["recipe_sha256"],
                            "after": context["verification"]["recipe_sha256"]})
        if old["revision"] != run["revision"]:
            changes.append({"id": "workflow", "field": "revision", "before": old["revision"], "after": run["revision"]})
        if old.get("nodes") and nodes:
            changes.extend(_changes(old["nodes"], nodes, ("target", "target_generation", "target_config_fingerprint",
                                                        "head", "environment", "sources", "conflicts"), "key"))
        changes.extend(_private_changes(previous, context))
        changes.extend(_changes(_timeline(runner, old, previous), timeline, (
            "kind", "role", "from_role", "state", "sha256", "script_sha256", "produced_file", "delivered_file",
            "exit_code", "version_id", "expected_version",
            "version_matched", "test", "definition_version", "verdict", "log_incomplete", "decision", "retries",
            "late_verdict"), "id"))
    tests = [s for s in timeline if s["kind"] == "test"]
    verdict = "not_evaluated"
    skipped = sum(step["state"] == "skipped" and not step.get("test_run_id") for step in tests)
    if len(tests) > skipped:
        verdict = "unknown"
        if any(s.get("verdict") == "fail" and s["state"] == "failed" and not s.get("log_incomplete") for s in tests):
            verdict = "fail"
        elif all(s.get("verdict") == "pass" and s["state"] == "succeeded" and s.get("test_run_id")
                 and not s.get("log_incomplete") for s in tests):
            verdict = "pass"
    verification = context.get("verification")
    scope = {k: verification[k] for k in ("mode", "source", "environment_id", "suite", "target", "recipe_sha256",
                                         "released") if k in verification} if verification else None
    return {"id": run_id, "request_id": run["request_id"], "workflow_id": run["workflow_id"],
            **({"verification": scope} if scope else {}),
            "name": run["name"], "revision": run["revision"],
            "tests_skipped": skipped,
            "state": run["state"], "test_verdict": verdict, "nodes": nodes, "timeline": timeline,
            "baseline": baseline, "changes": changes, "node_comparison": bool(baseline and nodes and old.get("nodes"))}

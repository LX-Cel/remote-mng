"""Bounded, human-readable evidence from an individual workflow attempt."""
from __future__ import annotations

import re

from .errors import RemoteError


CAPTURE_BYTES = 4096
_TERMINAL = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_ERROR_WORD = re.compile(r"error|fatal|denied|not found|no such|missing|exception|failed|cannot|错误|失败|不存在|拒绝", re.I)
_WRAPPER = re.compile(r"^Command (?:line \d+ failed|block stopped early\.)")
_LOG_REASONS = (
    (re.compile(r"(?:invalid|bad|corrupt) (?:tar |archive )?header|(?:tar|archive) header is invalid|not a tar archive", re.I),
     "日志提示压缩包头损坏或格式与解包命令不匹配。"),
    (re.compile(r"(?:gzip.*(?:invalid format|not in gzip format)|not in gzip format)", re.I),
     "日志提示文件格式与 gzip 不匹配。"),
    (re.compile(r"no space left on device", re.I), "日志提示存储空间不足。"),
    (re.compile(r"permission denied", re.I), "日志提示访问被拒绝。"),
    (re.compile(r"no such file or directory", re.I), "日志提示找不到文件或目录。"),
)


def safe_text(value):
    return _TERMINAL.sub("", str(value)).strip()


def command_lines(text):
    """Use exactly the line boundaries the workflow executes on both shell families."""
    return text.rstrip().replace("\r\n", "\n").split("\n") if text else []


def _log_excerpt(stderr, stdout):
    first = None
    for stream, parts in (("stderr", stderr), ("stdout", stdout)):
        for part in parts:
            for raw in (part or "").splitlines():
                line = safe_text(raw)
                if not line or _WRAPPER.match(line):
                    continue
                if _ERROR_WORD.search(line) or any(pattern.search(line) for pattern, _ in _LOG_REASONS):
                    return {"log_excerpt": line[:480], "excerpt_stream": stream, "error_in_excerpt": True}
                if first is None:
                    first = {"log_excerpt": line[:480], "excerpt_stream": stream}
    return first or {}


def command_logs(store, operation, *, failed, marker=None):
    """Keep output's downstream contract separate from stderr's independent clipping."""
    tails, heads, sizes, starts = {}, {}, {}, {}
    for stream in ("stdout", "stderr"):
        size = store.size(operation, stream)
        tail = store.read(operation, stream, max(0, size - CAPTURE_BYTES), CAPTURE_BYTES)
        sizes[stream], starts[stream] = size, tail["base_offset"]
        tails[stream] = tail["data"]
        if failed and tail["offset"] > tail["base_offset"]:
            heads[stream] = store.read(operation, stream, tail["base_offset"], CAPTURE_BYTES)["data"]
    evidence = {"output_truncated": sizes["stdout"] > CAPTURE_BYTES or bool(starts["stdout"]),
                "stderr_truncated": sizes["stderr"] > CAPTURE_BYTES or bool(starts["stderr"]),
                "stderr": tails["stderr"], "stream_sizes": sizes, "stream_starts": starts}
    if failed:
        if marker:
            # Only the per-attempt wrapper receipt can select a source line. It is
            # display evidence; it never authorizes a retry or changes the exit status.
            pattern = rf"(?m)^Command line (\d+) failed[^\n]*? \[rmg:{re.escape(marker)}\]\r?$"
            matches = re.findall(pattern, tails["stderr"])
            if len(matches) == 1:
                evidence["failed_line"] = int(matches[0])
        evidence.update(_log_excerpt((heads.get("stderr"), tails["stderr"]), (heads.get("stdout"), tails["stdout"])))
    return tails["stdout"].rstrip("\r\n"), evidence


def _log_links(run, spec, resource):
    target = run.get("bindings", {}).get(spec["role"])
    links = []
    if resource.get("session_id"):
        links.append({"kind": "session", "id": resource["session_id"], "purpose": "session"})
    if resource.get("job_id") and target:
        link = {"kind": "job", "id": resource["job_id"], "purpose": "job", "target": target}
        pin = run.get("target_bindings", {}).get(spec["role"], {}).get("target_generation")
        if pin:
            link["generation"] = pin
        links.append(link)
    for field, purpose in (("upload_operation_id", "upload"), ("download_operation_id", "download"),
                           ("operation_id", "upload" if spec["kind"] == "transfer" else "command")):
        operation = resource.get(field)
        if operation and not any(existing["id"] == operation for existing in links):
            links.append({"kind": "operation", "id": operation, "purpose": purpose})
    return links


def _cause(step, evidence, error, spec):
    reason = error.get("code") or step.get("reason") or evidence.get("reason")
    if reason == "version_mismatch":
        return f"版本不一致。预期 {evidence['expected_version']}，实际 {evidence['version_id']}。请核实部署和加载结果。"
    if reason == "version_invalid":
        return "未取得完整的单行版本号。请让命令只输出一个不含空格、颜色或提示符的公开版本标识。"
    if reason == "version_source_unavailable":
        return "上游未记录本次版本，已拦截版本核验命令。"
    if step["kind"] == "test":
        if reason == "workflow_test_mismatch":
            return "测试请求与本步记录不一致，不能使用该结果。请核对本次请求编号和设备。"
        if step["state"] == "unknown":
            return "测试尚无完整结论。请打开原测试核实结果，切勿重新提交。"
        if evidence.get("verdict") == "fail":
            return "本次交互测试未通过。请查看原测试的失败证据。"
        if evidence.get("test_state") in {"cancelled", "rejected"}:
            return "本次测试已取消或被拒绝，未取得通过结论。"
    if reason == "workflow_step_timeout":
        return "等待步骤完成超时，已派发操作的最终结果待核实。"
    if reason in ("manager_interrupted", "update_shutdown"):
        return "管理器在执行期间停止，尚未收到完成凭据。"
    if reason == "artifact_not_created_or_updated":
        return "命令已结束，本次没有生成或更新匹配的文件：" + (spec.get("produces") or spec.get("artifact") or "")
    if reason == "remote_digest_unconfirmed":
        return "接收端文件校验尚未确认，请核对本次传输记录。"
    if reason == "line_receipt_unconfirmed":
        return "命令进程已退出，但管理器未能读取本次逐行执行记录，无法确认所有命令是否完成。"
    if step["kind"] == "transfer":
        details = error.get("details") or {}
        for item in details.get("manifest", ()):
            if item.get("state") not in {"failed", "unknown"}:
                continue
            leaf = item.get("error") or {}
            error_type = (leaf.get("details") or {}).get("error_type")
            if error_type == "SFTPNoSuchFile":
                return "文件通道报告路径不存在，请检查源文件和接收目录。"
            if error_type == "SFTPPermissionDenied":
                return "文件通道拒绝访问，请检查传输账号对源文件和接收目录的权限。"
        if reason == "content_conflict":
            return "目标已存在同名文件，内容与本次要传的文件不同。"
    if step["state"] == "unknown":
        return error.get("message") or "已派发操作的最终结果待核实，请查看本次操作记录。"
    if (evidence.get("exit_code") not in (None, 0) and evidence.get("log_excerpt")
            and (evidence.get("error_in_excerpt") or evidence.get("excerpt_stream") == "stderr")):
        excerpt = evidence["log_excerpt"]
        return next((description for pattern, description in _LOG_REASONS if pattern.search(excerpt)), excerpt)
    if error.get("message"):
        return error["message"]
    if evidence.get("exit_code") is not None:
        desc = f"命令退出，退出码 {evidence['exit_code']}。"
        return desc + "没有记录到具体报错。"
    return "步骤失败，现有记录未提供具体原因。"


def step_diagnostic(run, step, spec, number, store=None):
    """Also render previous revisions which have only raw evidence and resource references."""
    evidence = step.get("evidence") or {}
    resource = step.get("resource") or {}
    legacy_command = ("stream_sizes" not in evidence and resource.get("operation_id")
                      and spec["kind"] in {"local", "remote"})
    if legacy_command and store is not None:
        try:
            _, logs = command_logs(store, resource["operation_id"], failed=True)
        except (RemoteError, OSError, ValueError):
            pass  # Operation logs may have expired; the run receipt is still useful.
        else:
            # Keep original fields if no persisted log bytes remain.
            if any(logs["stream_sizes"].values()):
                evidence = {**evidence, **logs}
    if "log_excerpt" not in evidence:
        stdout = step.get("output") if spec["kind"] in {"local", "remote"} else ""
        evidence = {**evidence, **_log_excerpt((evidence.get("stderr"),), (stdout,))}
    error = step.get("error") or evidence.get("error") or {}
    bindings = run.get("bindings", {})
    location = bindings.get(spec["role"], "")
    stage = ("artifact" if evidence.get("command_completed") or evidence.get("reason") == "artifact_not_created_or_updated"
             else spec["kind"])
    result = {"step_number": number, "state": step["state"], "stage": stage, "location": location,
              "reason": safe_text(_cause(step, evidence, error, spec))[:1200], "logs": _log_links(run, spec, resource),
              "stdout_truncated": bool(evidence.get("output_truncated")), "stderr_truncated": bool(evidence.get("stderr_truncated"))}
    field = (error.get("details") or {}).get("field")
    if field in {"source", "destination", "destination_dir", "cwd", "produces", "artifact", "action", "script"}:
        result["field"] = field
    elif stage == "artifact":
        result["field"] = "produces" if spec.get("produces") else "artifact"
    elif evidence.get("reason") in {"version_mismatch", "version_invalid", "version_source_unavailable"}:
        result["field"] = "action" if evidence["reason"] == "version_invalid" else "verify_version_from"
    elif spec["kind"] == "transfer" and error.get("code") in {"content_conflict", "already_exists"}:
        result["field"] = "destination_dir" if spec.get("destination_dir") else "destination"
    for key in ("exit_code", "stream_sizes", "stream_starts"):
        if evidence.get(key) is not None:
            result[key] = evidence[key]
    if evidence.get("log_excerpt"):
        result["excerpt"] = safe_text(evidence["log_excerpt"])[:480]
    if spec["kind"] in ("local", "remote", "job", "session"):
        if cwd := resource.get("cwd") or spec.get("cwd"):
            result["cwd"] = safe_text(cwd)
        elif spec["kind"] == "local" and location:
            result["cwd"] = location
        lines = command_lines(spec.get("action", ""))
        line = evidence.get("failed_line")
        if spec.get("command_mode") == "checked" and type(line) is int and 1 <= line <= len(lines):
            result.update(line_number=line, command=safe_text(lines[line - 1]))
            result.setdefault("field", "action")
        elif spec.get("script") or len(lines) == 1:
            result["command"] = safe_text(spec.get("script") or lines[0])
    if spec["kind"] == "transfer":
        result["source_location"] = resource.get("source_location") or bindings.get(spec.get("from_role") or spec.get("workspace"), "")
        result["source_path"] = resource.get("source_path") or spec.get("source", "")
        result["destination_path"] = resource.get("destination_path") or spec.get("destination") or spec.get("destination_dir", "")
    return result


def original_receipt(manager, intent):
    """A late receipt is useful only for precisely the originally dispatched operation."""
    try:
        record = manager.operation_request_get(intent["request_id"])
    except RemoteError:
        return None
    fields = ("request_id", "kind", "target", "target_generation", "start_parameters_hash",
              "local_path", "remote_path", "direction")
    if any(record.get(key) != intent[key] for key in fields if key in intent):
        return None
    owner = record.get("created_by") or {}
    if any(owner.get(key) != intent["owner"].get(key) for key in ("kind", "id")):
        return None
    return record


def observe_pending_receipts(manager, diagnostic, resource):
    receipts = []
    for purpose, intent in resource.get("original_requests", {}).items():
        field = {"command": "operation_id", "session": "session_id"}.get(purpose, purpose + "_operation_id")
        if purpose == "upload" and "upload_request_id" not in resource:
            field = "operation_id"  # Version-one transfers used this single resource field.
        if resource.get(field):
            continue
        receipt = {"purpose": purpose, "request_id": intent["request_id"], "status": "unconfirmed"}
        original = original_receipt(manager, intent)
        if original:
            receipt.update(status="confirmed", id=original["id"], observed_state=original["state"])
            kind = "session" if purpose == "session" else "operation"
            diagnostic["logs"].append({"kind": kind, "purpose": purpose, "id": original["id"]})
        receipts.append(receipt)
    if receipts:
        diagnostic["receipts"] = receipts

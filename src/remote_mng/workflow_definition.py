"""Portable workflow definitions. Machine bindings and execution receipts live outside this schema."""
from __future__ import annotations

import json
import re

from .errors import RemoteError

try:
    from ntpath import isreserved as windows_reserved_name
except ImportError:  # Python 3.11 and 3.12
    from pathlib import PureWindowsPath

    def windows_reserved_name(name):
        return PureWindowsPath(name).is_reserved()


FORMAT = "remote-mng.workflow"
MAX_DEFINITION = 256 * 1024
IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,47}\Z")
REFERENCE = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")
REQUIRED_FIELDS = {"format", "version", "name", "description", "roles", "requires", "steps"}
STEP_FIELDS = {"id", "label", "kind", "role", "needs", "when"}
EXTRA = {
    "local": {"script", "artifact", "cwd", "timeout", "command_mode"},
    "remote": {"script", "workspace", "cwd", "timeout", "command_mode"},
    "job": {"script", "workspace", "cwd", "timeout"},
    "session": {"expect", "session_from", "timeout"},
    "transfer": {"workspace", "source", "destination"},
    "confirm": set(), "report": set(),
}


def invalid(message):
    raise RemoteError("invalid_workflow", message)


def text(value, limit, *, empty=False):
    return (isinstance(value, str) and len(value) <= limit and "\0" not in value
            and (empty or bool(value.strip())))


def identifier(value):
    return (isinstance(value, str) and IDENTIFIER.fullmatch(value) is not None
            and value not in {"constructor", "prototype"})


def relative_file(value):
    """Check a round-trippable POSIX relative file path on all supported hosts."""
    if not text(value, 360) or len(value.split("/")) > 64:
        invalid("脚本或产物需要项目内的相对路径。")
    for part in value.split("/"):
        if (not part or part in {".", ".."} or part.endswith((" ", "."))
                or re.search(r'[<>:"\\|?*\x00-\x1f]', part)
                or windows_reserved_name(part)):
            invalid("请使用可在 Windows 和 Linux 使用的项目相对路径。")
    return value


def _fields(obj, required, allowed, label):
    if not isinstance(obj, dict) or not required <= obj.keys() <= allowed:
        invalid(f"{label}字段缺失或包含未支持的字段。")


def _unique_paths(paths):
    seen = set()
    for path in paths:
        key = relative_file(path).casefold()
        if key in seen:
            invalid("所需脚本存在重复路径。")
        seen.add(key)
    for path in seen:
        parents = path.split("/")
        if any("/".join(parents[:i]) in seen for i in range(1, len(parents))):
            invalid("所需文件和目录的名称发生冲突。")


def _step(step, roles, requires):
    if not isinstance(step, dict) or not isinstance(step.get("kind"), str) or step["kind"] not in EXTRA:
        invalid("发现未支持的步骤类型。")
    kind = step["kind"]
    _fields(step, STEP_FIELDS, STEP_FIELDS | {"action"} | EXTRA[kind], "步骤")
    if not identifier(step["id"]) or not text(step["label"], 120):
        invalid("请填写有效的步骤编号和名称。")
    script = step.get("script")
    action = step.get("action", "")
    if "command_mode" in step and (step["command_mode"] != "checked" or script is not None):
        invalid("逐行检查只适用于直接填写的普通命令。")
    if not text(action, 9600, empty=True):
        invalid("动作或命令需要 UTF-8 文本。")
    if script is not None:
        if not isinstance(script, str) or script not in requires or action.strip():
            invalid("选择脚本时请引用已声明的文件，并留空命令。")
    elif not action.strip() and kind not in {"transfer", "confirm", "report"}:
        invalid("请为步骤填写命令或选择脚本。")
    if "workspace" in step and (not isinstance(step["workspace"], str)
                                or roles.get(step["workspace"]) != "workspace"):
        invalid("步骤的项目目录引用无效。")
    expected = {"local": "workspace", "remote": "device", "job": "device",
                "session": "device", "transfer": "device"}.get(kind)
    role = step["role"]
    if (not isinstance(role, str) or (role and role not in roles)
            or (expected and roles.get(role) != expected)):
        invalid("步骤需要绑定匹配的设备或项目目录。")
    needs = step["needs"]
    if (not isinstance(needs, list) or len(needs) > 96 or not all(identifier(k) for k in needs)
            or len(set(needs)) != len(needs)):
        invalid("步骤前置依赖需要唯一有效的编号。")
    if step["when"] not in ("success", "settled", "failure") or (not needs and step["when"] == "failure"):
        invalid("步骤执行条件与前置依赖不匹配。")
    if "timeout" in step and (type(step["timeout"]) is not int or not 1 <= step["timeout"] <= 86400):
        invalid("超时需为 1 至 86400 之间的整秒数。")
    if "artifact" in step:
        relative_file(step["artifact"])
    if "cwd" in step:
        cwd = step["cwd"]
        if kind == "local":
            if cwd != ".":
                relative_file(cwd)
        elif not text(cwd, 4096) or not cwd.startswith("/") or any(c in cwd for c in "\r\n"):
            invalid("远端工作目录需为绝对路径。")
    if kind == "transfer" and any(field in step for field in ("source", "destination", "workspace")):
        if not all(text(step.get(k), 4096) for k in ("source", "destination", "workspace")):
            invalid("上传步骤需指定项目目录、来源和目标路径。")
        if not REFERENCE.fullmatch(step["source"]):
            relative_file(step["source"])
        if not step["destination"].startswith("/") or any(c in step["destination"] for c in "\r\n"):
            invalid("上传到设备的文件路径必须是绝对路径。")
    if kind == "session":
        if not text(step.get("expect"), 2048) or any(c in action for c in "\r\n"):
            invalid("终端步骤需提供单行输入和最多 2048 字符的期望输出。")
        if step.get("timeout", 60) > 60:
            invalid("终端步骤等待期望输出的时长最多为 60 秒。")
        if "session_from" in step and not identifier(step["session_from"]):
            invalid("会话来源需要上游终端步骤编号。")


def _check_session_order(steps, ancestors):
    shared = {}
    for key, step in steps.items():
        if step["kind"] != "session":
            continue
        first = key
        while "session_from" in steps[first]:
            first = steps[first]["session_from"]
        for other in shared.setdefault(first, []):
            if key in ancestors[other] or other in ancestors[key]:
                continue
            prior = steps[other]
            if set(step["needs"]) == set(prior["needs"]) and {step["when"], prior["when"]} == {"success", "failure"}:
                continue
            invalid("多个步骤可能同时输入同一个终端。请用前置步骤明确终端操作的先后顺序。")
        shared[first].append(key)


def validate_definition(doc):
    _fields(doc, REQUIRED_FIELDS, REQUIRED_FIELDS, "工作流")
    if doc["format"] != FORMAT or type(doc["version"]) is not int or doc["version"] != 1:
        invalid("工作流格式或版本不受支持。")
    if not text(doc["name"], 100) or not text(doc["description"], 1600, empty=True):
        invalid("请填写工作流名称和有效说明。")
    for field, maximum in (("roles", 24), ("requires", 48), ("steps", 96)):
        if not isinstance(doc[field], list) or len(doc[field]) > maximum:
            invalid(f"{field} 的数量超出范围。")
    if not doc["steps"]:
        invalid("请至少添加一个步骤。")
    roles = {}
    for role in doc["roles"]:
        _fields(role, {"key", "label", "kind"}, {"key", "label", "kind"}, "绑定位置")
        key = role["key"]
        if (not identifier(key) or key in roles or role["kind"] not in ("device", "workspace")
                or not text(role["label"], 100)):
            invalid("绑定位置的编号、名称或类型不正确。")
        roles[key] = role["kind"]
    _unique_paths(doc["requires"])
    steps = {}
    for step in doc["steps"]:
        _step(step, roles, doc["requires"])
        if step["id"] in steps:
            invalid("步骤编号不能重复。")
        steps[step["id"]] = step
    ancestors = {}
    visiting = set()

    def visit(key):
        if key not in steps or key in visiting:
            invalid("依赖了不存在的步骤或形成循环。")
        if key not in ancestors:
            visiting.add(key)
            result = set(steps[key]["needs"])
            for parent in steps[key]["needs"]:
                result.update(visit(parent))
            visiting.remove(key)
            ancestors[key] = result
        return ancestors[key]

    for key, step in steps.items():
        parents = visit(key)
        if "session_from" in step:
            source = step["session_from"]
            if source not in parents or steps[source]["kind"] != "session" or steps[source]["role"] != step["role"]:
                invalid("请使用同一设备的上游终端会话。")
        for field in ("action", "source", "destination"):
            value = step.get(field, "")
            for match in REFERENCE.finditer(value):
                parts = match[1].split(".")
                if len(parts) == 2 and parts[0] == "roles" and parts[1] in roles:
                    continue
                if len(parts) == 3 and parts[0] == "steps" and parts[1] in parents and parts[2] == "output":
                    continue
                invalid(f"步骤 {key} 引用了不存在的绑定位置或上游输出。")
            if "{{" in REFERENCE.sub("", value):
                invalid(f"步骤 {key} 的引用未闭合。")
    _check_session_order(steps, ancestors)
    try:
        size = len(encode_json(doc))
    except (UnicodeError, ValueError, TypeError, RecursionError):
        invalid("工作流必须是有效的 UTF-8 JSON 文档。")
    if size > MAX_DEFINITION:
        invalid("工作流定义不能超过 256 KiB。")
    return doc


def encode_json(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")

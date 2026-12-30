"""Portable workflow definitions. Machine bindings and execution receipts live outside this schema."""
from __future__ import annotations

import json
import math
from pathlib import PurePosixPath, PureWindowsPath
import re

from .errors import RemoteError
from .workflow_links import check_links

try:
    from ntpath import isreserved as windows_reserved_name
except ImportError:  # Python 3.11 and 3.12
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
    "test": {"test", "parameters"},
    "extension": {"capability", "input", "evidence_from"},
    "transfer": {"workspace", "source", "destination"},
    "confirm": set(), "report": set(),
}


def invalid(message, field=None, **details):
    if field:
        details["field"] = field
    raise RemoteError("invalid_workflow", message, details)


def text(value, limit, *, empty=False):
    return (isinstance(value, str) and len(value) <= limit and "\0" not in value
            and (empty or bool(value.strip())))


def identifier(value):
    return (isinstance(value, str) and IDENTIFIER.fullmatch(value) is not None
            and value not in {"constructor", "prototype"})


def relative_file(value, *, field=None):
    """Check a round-trippable POSIX relative file path on all supported hosts."""
    if not text(value, 360) or len(value.split("/")) > 64:
        invalid("脚本或产物需要项目内的相对路径。", field)
    for part in value.split("/"):
        if (not part or part in {".", ".."} or part.endswith((" ", "."))
                or re.search(r'[<>:"\\|?*\x00-\x1f]', part)
                or windows_reserved_name(part)):
            invalid("请使用可在 Windows 和 Linux 使用的项目相对路径。", field)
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


def _environment_path(value, role_kind, field):
    pattern = field == "produces"
    directory = field in {"cwd", "destination_dir"}
    if (not text(value, 4096) or any(ord(c) < 32 for c in value)
            or "{{" in value or "}}" in value):
        invalid("请填写所选环境中的文件或目录路径。", field)
    if role_kind == "device":
        path = PurePosixPath(value)
        if not path.is_absolute():
            invalid("请填写所选设备上的绝对路径，例如 /opt。", field)
    else:
        # Definitions may be authored or imported from another OS. Resolve on
        # the bound manager only when running.
        path = PurePosixPath(value) if value.startswith("/") and not value.startswith("//") else PureWindowsPath(value)
        if isinstance(path, PureWindowsPath) and (
            ((path.drive or path.root) and not path.is_absolute()) or value.startswith(("\\\\?\\", "\\\\.\\"))
        ):
            invalid("请填写完整的本机绝对路径或项目相对路径。", field)
    if ".." in path.parts or (not directory and (not path.name or value.endswith(("/", "\\")))):
        invalid("请填写确定的路径，文件路径须包含文件名。", field)
    literal = str(path.parent) if pattern else str(path)
    if any(c in literal for c in "*?") or ("**" in path.name and pattern):
        if field == "source":
            invalid("指定已有文件时请填写完整文件名。要用 * 或 ? 匹配本次产物，请选择前面步骤生成的文件。", field)
        if directory:
            invalid("目录需要具体路径，不能包含 * 或 ?。", field)
        invalid("产物匹配式只允许在文件名中使用 * 或 ?，不支持 **。", field)


def _step(step, roles, requires, version):
    if not isinstance(step, dict) or not isinstance(step.get("kind"), str) or step["kind"] not in EXTRA:
        invalid("发现未支持的步骤类型。")
    kind = step["kind"]
    extra = EXTRA[kind]
    if version == 2 and kind in {"local", "remote"}:
        extra = extra | {"produces", "capture_version", "verify_version_from", "argument"}
    relay = version == 2 and kind == "transfer" and ("from_role" in step or "destination_dir" in step)
    if relay:
        extra = {"from_role", "source", "destination_dir", "overwrite"}
    _fields(step, STEP_FIELDS, STEP_FIELDS | {"action"} | extra, "步骤")
    if not identifier(step["id"]) or not text(step["label"], 120):
        invalid("请填写有效的步骤编号和名称。")
    script = step.get("script")
    action = step.get("action", "")
    if "command_mode" in step and (step["command_mode"] != "checked" or script is not None):
        invalid("逐行检查只适用于直接填写的普通命令。")
    if not text(action, 9600, empty=True):
        invalid("动作或命令需要 UTF-8 文本。", "action")
    if "argument" in step:
        arg = step["argument"]
        keys = {"label", "options", "default_option"}
        _fields(arg, keys, keys, "运行参数")
        options = arg["options"]
        if (not text(arg["label"], 60) or not isinstance(options, list) or not 1 <= len(options) <= 32
                or not all(isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.+-]{0,79}", v)
                           for v in options)
                or arg["default_option"] not in options or len(set(options)) != len(options)
                or not re.fullmatch(r"[A-Za-z0-9_./-]+(?: +[A-Za-z0-9_./:@+=,-]+)*", action.strip(" "))
                or "capture_version" in step or "verify_version_from" in step or script is not None):
            invalid("运行参数只能追加到简单单行命令，选项须为不重复的公开标识。", "argument")
    if script is not None:
        if not isinstance(script, str) or script not in requires or action.strip():
            invalid("选择脚本时请引用已声明的文件，并留空命令。", "script")
        relative_file(script, field="script")
    elif kind == "extension":
        from .extensions.contract import encode
        from .extensions.host import split_id
        params = step.get("input", {})
        if (version != 2 or action.strip() or not isinstance(params, dict)
                or any(type(value) not in (int, float, str, bool) for value in params.values())
                or "evidence_from" in step and not identifier(step["evidence_from"])):
            invalid("扩展步骤需要版本 2 和固定的公开参数。", "input")
        split_id(step.get("capability"))
        encode(params)
    elif kind == "test":
        if version != 2 or action.strip() or not text(step.get("test"), 80) or not re.fullmatch(r"[\w.-]+", step["test"]):
            invalid("请在版本 2 的工作流中选择交互测试，不能直接填写命令。", "test")
        params = step.get("parameters", {})
        if (not isinstance(params, dict) or len(params) > 64 or any(
            not isinstance(k, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", k)
            or k in {"run_id", "remote_id"} or type(v) not in (str, int, float, bool)
            or (isinstance(v, str) and (len(v) > 512 or re.search(r"[\x00-\x1f\x7f-\x9f]", v)))
            or (type(v) is int and v.bit_length() > 1023) or (type(v) is float and not math.isfinite(v))
            for k, v in params.items()
        )):
            invalid("测试参数请使用测试定义中的名称和固定文本、数字或布尔值。", "parameters")
    elif not action.strip() and kind not in {"transfer", "confirm", "report"}:
        invalid("请为步骤填写命令或选择脚本。", "action")
    if "workspace" in step and (not isinstance(step["workspace"], str)
                                or roles.get(step["workspace"]) != "workspace"):
        invalid("步骤的项目目录引用无效。", "workspace")
    expected = {"local": "workspace", "remote": "device", "job": "device",
                "session": "device", "test": "device", "transfer": "device"}.get(kind)
    role = step["role"]
    if (not isinstance(role, str) or (role and role not in roles)
            or (expected and not relay and roles.get(role) != expected) or (relay and role not in roles)):
        invalid("步骤需要绑定匹配的设备或项目目录。", "role")
    if kind == "extension" and role and roles.get(role) != "device":
        invalid("扩展步骤只能绑定设备角色。", "role")
    needs = step["needs"]
    if (not isinstance(needs, list) or len(needs) > 96 or not all(identifier(k) for k in needs)
            or len(set(needs)) != len(needs)):
        invalid("步骤前置依赖需要唯一有效的编号。", "needs")
    if step["when"] not in ("success", "settled", "failure") or (not needs and step["when"] == "failure"):
        invalid("步骤执行条件与前置依赖不匹配。", "when")
    if kind == "test" and step["when"] != "success":
        invalid("交互测试仅在前置步骤全部成功后执行。", "when")
    if "capture_version" in step or "verify_version_from" in step:
        if ("capture_version" in step and (step["capture_version"] is not True or "verify_version_from" in step)
                or "verify_version_from" in step and not identifier(step["verify_version_from"])):
            invalid("版本步骤只能选择记录版本，或与上游记录的版本核对。", "verify_version_from")
        if ({"script", "produces", "artifact"}.intersection(step) or step["when"] != "success"
                or "{{" in action or re.search(r"[\r\n]", action.rstrip("\r\n"))):
            invalid("请单独用一行固定命令读取版本，仅在前置成功后执行，不能引用其他输出或生成文件。", "action")
    if "timeout" in step and (type(step["timeout"]) is not int or not 1 <= step["timeout"] <= 86400):
        invalid("超时需为 1 至 86400 之间的整秒数。", "timeout")
    if "artifact" in step:
        relative_file(step["artifact"], field="artifact")
    if "produces" in step:
        if "artifact" in step:
            invalid("请只指定一次本步生成的文件。", "produces")
        _environment_path(step["produces"], roles[role], "produces")
    if "cwd" in step:
        cwd = step["cwd"]
        if version == 2 and kind in {"local", "remote"}:
            _environment_path(cwd, roles[role], "cwd")
        elif kind == "local":
            if cwd != ".":
                relative_file(cwd, field="cwd")
        elif not text(cwd, 4096) or not cwd.startswith("/") or any(c in cwd for c in "\r\n"):
            invalid("远端工作目录需为绝对路径。", "cwd")
    if relay:
        if action.strip():
            invalid("传文件步骤只接收来源和目的地；要执行命令请另加一步。")
        if "overwrite" in step and type(step["overwrite"]) is not bool:
            invalid("是否覆盖同名文件须为布尔值。")
        origin = step.get("from_role")
        if not isinstance(origin, str) or origin not in roles:
            invalid("请选择文件的来源环境。", "from_role")
        if not text(step.get("source"), 4096):
            invalid("请选择要传输的源文件。", "source")
        if not REFERENCE.fullmatch(step["source"]):
            _environment_path(step["source"], roles[origin], "source")
        _environment_path(step.get("destination_dir"), roles[role], "destination_dir")
    elif kind == "transfer" and any(field in step for field in ("source", "destination", "workspace")):
        if not all(text(step.get(k), 4096) for k in ("source", "destination", "workspace")):
            invalid("上传步骤需指定项目目录、来源和目标路径。")
        if not REFERENCE.fullmatch(step["source"]):
            relative_file(step["source"], field="source")
        if not step["destination"].startswith("/") or any(c in step["destination"] for c in "\r\n"):
            invalid("上传到设备的文件路径必须是绝对路径。", "destination")
    if kind == "session":
        if not text(step.get("expect"), 2048) or any(c in action for c in "\r\n"):
            invalid("终端步骤需提供单行输入和最多 2048 字符的期望输出。",
                    "action" if any(c in action for c in "\r\n") else "expect")
        if step.get("timeout", 60) > 60:
            invalid("终端步骤等待期望输出的时长最多为 60 秒。", "timeout")
        if "session_from" in step and not identifier(step["session_from"]):
            invalid("会话来源需要上游终端步骤编号。", "session_from")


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


def role_requirements(definition):
    """Describe device eligibility without putting local bindings in a portable recipe."""
    required = {r["key"]: set() for r in definition["roles"] if r["kind"] == "device"}
    tests = {}
    actions = {"remote": "exec", "job": "job", "session": "session", "transfer": "upload", "test": "test"}
    for step in definition["steps"]:
        if step.get("from_role") in required:
            required[step["from_role"]].add("download")
        role = step["role"]
        if role not in required:
            continue
        if step["kind"] in actions:
            required[role].add(actions[step["kind"]])
        if step["kind"] == "test":
            tests.setdefault(role, set()).add(step["test"])
        if step.get("produces"):
            required[role].add("download")
    return {"role_actions": {key: sorted(names) for key, names in required.items()},
            "role_tests": {key: sorted(names) for key, names in tests.items()}}


def validate_draft(doc):
    """New tasks may omit the title. Never copy arguments or paths into it."""
    if not isinstance(doc, dict) or "name" in doc:
        return validate_definition(doc)
    result = validate_definition({**doc, "name": "新任务"})
    steps = result["steps"]
    step = steps[0]
    if len(steps) > 1:
        name = f"{len(steps)} 步任务"
    elif step["kind"] in {"remote", "local", "job"}:
        words = step.get("action", "").split(None, 1)
        name = "后台作业" if step["kind"] == "job" else "常用命令"
        if words and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_.-]{0,39}", words[0]):
            name = words[0]
    elif step["kind"] == "test":
        name = "交互测试 · " + step["test"]
    else:
        name = {"transfer": "传输文件", "session": "前台会话", "report": "生成报告"}.get(step["kind"], "新任务")
    result["name"] = name
    if len(encode_json(result)) > MAX_DEFINITION:
        invalid("工作流定义不能超过 256 KiB。")
    return result


def validate_definition(doc):
    _fields(doc, REQUIRED_FIELDS, REQUIRED_FIELDS | {"path_links"}, "工作流")
    if doc["format"] != FORMAT or type(doc["version"]) is not int or doc["version"] not in {1, 2}:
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
    steps = {}
    for number, step in enumerate(doc["steps"], 1):
        try:
            _step(step, roles, doc["requires"], doc["version"])
        except RemoteError as exc:
            details = {**exc.details, "step_number": number}
            if isinstance(step, dict) and identifier(step.get("id")):
                details["step_id"] = step["id"]
            raise RemoteError(exc.code, f"第 {number} 步：{exc.message}", details) from exc
        if step["id"] in steps:
            invalid("步骤编号不能重复。")
        steps[step["id"]] = step
    _unique_paths(doc["requires"])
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

    for number, (key, step) in enumerate(steps.items(), 1):
        parents = visit(key)
        if "evidence_from" in step and step["evidence_from"] not in parents:
            invalid("请从上游步骤中选择证据来源。", "evidence_from", step_id=key, step_number=number)
        if "verify_version_from" in step:
            source = step["verify_version_from"]
            if source not in parents or not steps[source].get("capture_version"):
                invalid(f"第 {number} 步需要选择记录了版本的上游命令。", "verify_version_from",
                        step_id=key, step_number=number)
        if "session_from" in step:
            source = step["session_from"]
            if source not in parents or steps[source]["kind"] != "session" or steps[source]["role"] != step["role"]:
                invalid("请使用同一设备的上游终端会话。")
        for field in ("action", "source", "destination"):
            value = step.get(field, "")
            for match in REFERENCE.finditer(value):
                parts = match[1].split(".")
                if field == "source" and "from_role" in step:
                    previous = steps.get(parts[1], {}) if len(parts) == 3 else {}
                    if (not previous or parts[0] != "steps" or parts[2] != "output" or parts[1] not in parents
                            or previous["role"] != step["from_role"]
                            or not (previous.get("produces") or previous.get("artifact") or previous["kind"] == "transfer")):
                        invalid("传输来源必须是同一来源环境中，上游步骤实际生成或收到的文件。",
                                field, step_id=key, step_number=number)
                if len(parts) == 2 and parts[0] == "roles" and parts[1] in roles:
                    continue
                if len(parts) == 3 and parts[0] == "steps" and parts[1] in parents and parts[2] == "output":
                    previous = steps[parts[1]]
                    if (doc["version"] == 2 and field == "action" and step["kind"] in {"local", "remote", "job"}
                            and (previous.get("produces") or previous.get("artifact") or previous["kind"] == "transfer")
                            and previous["role"] != step["role"]):
                        invalid(f"第 {number} 步使用的文件在另一个环境。请先传文件，再引用接收后的文件。",
                                field, step_id=key, step_number=number)
                    continue
                invalid(f"第 {number} 步引用了不存在的绑定位置或上游输出。", field, step_id=key, step_number=number)
            if "{{" in REFERENCE.sub("", value):
                invalid(f"第 {number} 步的引用未闭合。", field, step_id=key, step_number=number)
    _check_session_order(steps, ancestors)
    check_links(doc)
    try:
        size = len(encode_json(doc))
    except (UnicodeError, ValueError, TypeError, RecursionError):
        invalid("工作流必须是有效的 UTF-8 JSON 文档。")
    if size > MAX_DEFINITION:
        invalid("工作流定义不能超过 256 KiB。")
    return doc


def encode_json(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")

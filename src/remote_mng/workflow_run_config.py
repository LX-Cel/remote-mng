"""Editable workflow locations and the settings captured for a single run."""

from copy import deepcopy
from pathlib import PurePosixPath, PureWindowsPath
import re

from .errors import RemoteError
from .workflow_definition import REFERENCE, identifier, text, validate_definition
from .workflow_links import check_links, linked_path


PATH_LABELS = {
    "cwd": "工作目录",
    "produces": "产物路径",
    "artifact": "产物路径",
    "source": "来源文件",
    "destination_dir": "接收目录",
    "destination": "目标文件",
    "command_dir": "命令中的目录",
}


_ABSOLUTE = re.compile(r"/[A-Za-z0-9_.+-]+(?:/[A-Za-z0-9_.+-]+)*")
_SIMPLE = re.compile(r"[A-Za-z0-9_./+-]+(?: +[A-Za-z0-9_./:@+=,-]+)*")


def _command_dir(step):
    """Recognize only literal POSIX 'cd /dir' followed by simple commands.

    No shell evaluation, quoting, expansion, pipes or script parsing. Rewriting
    is limited to complete path arguments under the same directory.
    """
    if (step["kind"] != "remote" or step.get("script") or step.get("capture_version")
            or step.get("verify_version_from") or step.get("argument")):
        return None
    lines = re.split(r"\n| && ", step.get("action", ""))
    if len(lines) < 2 or not lines[0].startswith("cd "):
        return None
    root = lines[0][3:]
    if not _ABSOLUTE.fullmatch(root) or {".", ".."}.intersection(root.split("/")):
        return None
    for line in lines[1:]:
        if not _SIMPLE.fullmatch(line) or line.split(" ", 1)[0] == "cd":
            return None
        for word in line.split():
            if ".." in word.split("/"):
                return None
            if word == root or word.startswith(root + "/"):
                continue
            if root in word or re.search(r"(?:^|[=:])/", word):
                return None
        if line.startswith(root + "/") or line.split(" ", 1)[0] == root:
            return None
    return root


def _move_command(step, root, path, *, device_changed):
    if not _ABSOLUTE.fullmatch(path) or {".", ".."}.intersection(path.split("/")):
        raise RemoteError("invalid_params", "命令目录需为简单绝对路径，不能包含空格、上级目录或 Shell 符号。")
    step["action"] = re.sub(r"(?<= )" + re.escape(root) + r"(?=/| |\n|$)", lambda _: path, step["action"])
    if (path != root or device_changed) and step.get("command_mode") != "checked":
        # Do not run in the login directory if cd to the new location fails.
        step["action"] = step["action"].replace("\n", " && ")
    if _command_dir(step) != path:
        raise RemoteError("invalid_params", "命令中的路径无法安全区分，请单独编辑命令。")


def path_fields(definition):
    for step in definition["steps"]:
        for field, label in PATH_LABELS.items():
            value = _command_dir(step) if field == "command_dir" else step.get(field)
            if not value or REFERENCE.search(value):
                continue
            role = (step.get("from_role") or step.get("workspace")) if field == "source" else step["role"]
            yield {
                "step_id": step["id"], "step_label": step["label"], "field": field, "role": role,
                "label": label, "value": value,
            }


def normalize_settings(settings):
    if settings is None:
        return {}
    extra = {"arguments", "test_parameters", "path_links"}
    if not isinstance(settings, dict) or settings.keys() - ({"bindings", "paths", "expected_target_generations"} | extra):
        raise RemoteError("invalid_params", "本次运行配置含有不支持的字段。")
    for field in ("arguments", "test_parameters"):
        values = settings.get(field, {})
        if (not isinstance(values, dict) or len(values) > 96
                or not all(identifier(k) and (text(v, 80) if field == "arguments" else isinstance(v, dict))
                           for k, v in values.items())):
            raise RemoteError("invalid_params", "请按步骤指定本次运行参数。")
    bindings = settings.get("bindings", {})
    if (not isinstance(bindings, dict) or len(bindings) > 24
            or any(not identifier(role) or not text(value, 4096) for role, value in bindings.items())):
        raise RemoteError("invalid_params", "请按角色填写本次运行的设备或项目目录。")
    paths = settings.get("paths", {})
    if not isinstance(paths, dict) or len(paths) > 96:
        raise RemoteError("invalid_params", "请按步骤填写本次运行的路径。")
    for step_id, values in paths.items():
        if (not identifier(step_id) or not isinstance(values, dict) or not values
                or values.keys() - PATH_LABELS.keys() or any(
                    not text(value, 4096) or "{{" in value or "}}" in value or any(ord(c) < 32 for c in value)
                    for value in values.values()
                )):
            raise RemoteError("invalid_params", "请按步骤和路径类型填写完整路径。")
    generations = settings.get("expected_target_generations", {})
    if (not isinstance(generations, dict) or len(generations) > 24
            or any(not identifier(role) or not text(value, 160) for role, value in generations.items())):
        raise RemoteError("invalid_params", "设备身份必须与选定的角色对应。")
    result = {key: value for key, value in (
        ("bindings", bindings), ("paths", paths), ("expected_target_generations", generations),
    ) if value}
    result.update({key: settings[key] for key in extra if key in settings})
    return result


def settings_snapshot(definition, bindings, devices):
    paths = {}
    linked = {link["target"] for link in definition.get("path_links", [])}
    for row in path_fields(definition):
        if row["step_id"] + "." + row["field"] not in linked:
            paths.setdefault(row["step_id"], {})[row["field"]] = row["value"]
    result = {
        "bindings": dict(bindings), "paths": paths,
        "expected_target_generations": {role: device["target_generation"] for role, device in devices.items()},
    }
    if "path_links" in definition:
        result["path_links"] = deepcopy(definition["path_links"])
    args = {s["id"]: s["argument"]["default_option"] for s in definition["steps"] if "argument" in s}
    tests = {s["id"]: s["parameters"] for s in definition["steps"] if s["kind"] == "test" and s.get("parameters")}
    if args:
        result["arguments"] = args
    if tests:
        result["test_parameters"] = tests
    return result


def _transfer_label(step):
    route = " → ".join(filter(None, (step.get("source"), step.get("destination_dir") or step.get("destination"))))
    return (route.strip().split("\n", 1)[0].removesuffix("\r") or "传文件")[:120]


def edited_definition(record, settings, remembered):
    definition = deepcopy(record["definition"])
    roles = {role["key"]: role["kind"] for role in definition["roles"]}
    supplied_bindings = settings.get("bindings", {})
    if supplied_bindings.keys() - roles.keys():
        raise RemoteError("invalid_params", "本次配置包含工作流中没有的角色。")
    bindings = {**record["bindings"], **supplied_bindings}
    steps = {step["id"]: step for step in definition["steps"]}
    if "path_links" in settings:
        definition["path_links"] = deepcopy(settings["path_links"])
    check_links(definition, verify_paths=False)
    links = {item["target"]: item for item in definition.get("path_links", [])}
    for key, value in settings.get("arguments", {}).items():
        if "argument" not in steps.get(key, {}):
            raise RemoteError("invalid_params", "请为已声明运行参数的命令选择值。")
        steps[key]["argument"]["default_option"] = value
    for key, values in settings.get("test_parameters", {}).items():
        if steps.get(key, {}).get("kind") != "test":
            raise RemoteError("invalid_params", "请为交互测试步骤设置参数。")
        steps[key].setdefault("parameters", {}).update(values)
    fields = list(path_fields(definition))
    supplied = {(step_id, field): value for step_id, paths in settings.get("paths", {}).items()
                for field, value in paths.items()}
    if supplied.keys() - {(row["step_id"], row["field"]) for row in fields}:
        raise RemoteError("invalid_params", "本次配置包含不可更改的步骤路径。")
    missing_roles = [role for role in roles if not bindings.get(role)]
    by_key = {row["step_id"] + "." + row["field"]: row for row in fields}
    for row in fields:
        key = row["step_id"], row["field"]
        if ".".join(key) in links:
            if key in supplied:
                raise RemoteError("invalid_params", "请修改关联的起始目录，或先解除该路径的关联。")
            continue
        role = row["role"]
        value = row["value"]
        if role in missing_roles:
            value = supplied.get(key)
        elif key in supplied:
            value = supplied[key]
        elif supplied_bindings.get(role, record["bindings"].get(role)) != record["bindings"].get(role):
            # A location on another device must be reviewed for that device. A
            # project-relative path keeps its meaning when its local root changes.
            if roles[role] == "device":
                value = remembered.get(key)
            elif PurePosixPath(value).is_absolute() or PureWindowsPath(value).anchor:
                value = None
        row.update(value=value, required=value is None)
        if value is not None:
            if row["field"] == "command_dir":
                step = steps[row["step_id"]]
                _move_command(step, _command_dir(step), value,
                              device_changed=bindings.get(role) != record["bindings"].get(role))
                row["command"] = step["action"]
            else:
                steps[row["step_id"]][row["field"]] = value
    for target, link in links.items():
        row = by_key[target]
        base = by_key[link["source"]]["value"]
        value = linked_path(base, link["suffix"], local=roles[row["role"]] == "workspace") if base else None
        row.update(value=value, required=False, linked_to=link["source"], suffix=link["suffix"])
        if value is None:
            root, field = link["source"].split(".")
            value = linked_path(steps[root][field], link["suffix"], local=roles[row["role"]] == "workspace")
        steps[row["step_id"]][row["field"]] = value
    # Checklist labels are generated from the transfer route. Keep the label
    # in this run's snapshot consistent with the actual route.
    for saved in record["definition"]["steps"]:
        if saved["kind"] == "transfer" and saved["label"] == _transfer_label(saved):
            step = steps[saved["id"]]
            step["label"] = _transfer_label(step)
    for row in fields:
        row["step_label"] = steps[row["step_id"]]["label"]
    # Missing roots are displayed as unresolved and blocked before preflight.
    validate_definition(definition)
    return definition, {
        "bindings": bindings,
        "path_links": list(links.values()),
        "fields": fields,
        "missing_roles": missing_roles,
        "missing_paths": [row for row in fields if row["required"]],
    }

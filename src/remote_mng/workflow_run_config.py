"""Editable workflow locations and the settings captured for a single run."""

from copy import deepcopy
from pathlib import PurePosixPath, PureWindowsPath

from .errors import RemoteError
from .workflow_definition import REFERENCE, identifier, text, validate_definition


PATH_LABELS = {
    "cwd": "工作目录",
    "produces": "产物路径",
    "artifact": "产物路径",
    "source": "来源文件",
    "destination_dir": "接收目录",
    "destination": "目标文件",
}


def path_fields(definition):
    for step in definition["steps"]:
        for field, label in PATH_LABELS.items():
            if field not in step or REFERENCE.search(step[field]):
                continue
            role = (step.get("from_role") or step.get("workspace")) if field == "source" else step["role"]
            yield {
                "step_id": step["id"], "step_label": step["label"], "field": field, "role": role,
                "label": label, "value": step[field],
            }


def normalize_settings(settings):
    if settings is None:
        return {}
    if not isinstance(settings, dict) or settings.keys() - {"bindings", "paths", "expected_target_generations"}:
        raise RemoteError("invalid_params", "本次运行配置只接受设备、项目目录和步骤路径。")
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
    return {key: value for key, value in (
        ("bindings", bindings), ("paths", paths), ("expected_target_generations", generations),
    ) if value}


def settings_snapshot(definition, bindings, devices):
    paths = {}
    for row in path_fields(definition):
        paths.setdefault(row["step_id"], {})[row["field"]] = row["value"]
    return {
        "bindings": dict(bindings), "paths": paths,
        "expected_target_generations": {role: device["target_generation"] for role, device in devices.items()},
    }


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
    fields = list(path_fields(definition))
    supplied = {(step_id, field): value for step_id, paths in settings.get("paths", {}).items()
                for field, value in paths.items()}
    if supplied.keys() - {(row["step_id"], row["field"]) for row in fields}:
        raise RemoteError("invalid_params", "本次配置包含不可更改的步骤路径。")
    missing_roles = [role for role in roles if not bindings.get(role)]
    for row in fields:
        key = row["step_id"], row["field"]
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
            steps[row["step_id"]][row["field"]] = value
    # Checklist labels are generated from the transfer route. Keep the label
    # in this run's snapshot consistent with the actual route.
    for saved in record["definition"]["steps"]:
        if saved["kind"] == "transfer" and saved["label"] == _transfer_label(saved):
            step = steps[saved["id"]]
            step["label"] = _transfer_label(step)
    for row in fields:
        row["step_label"] = steps[row["step_id"]]["label"]
    validate_definition(definition)
    return definition, {
        "bindings": bindings,
        "fields": fields,
        "missing_roles": missing_roles,
        "missing_paths": [row for row in fields if row["required"]],
    }

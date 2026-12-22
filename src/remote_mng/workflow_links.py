"""Run locations link structured paths only, never commands or script bodies."""
from pathlib import PurePosixPath, PureWindowsPath

from .errors import RemoteError


def _invalid(message):
    raise RemoteError("invalid_workflow", message, {"field": "path_links"})


def linked_path(base, suffix, *, local):
    if not suffix:
        return base
    path = PureWindowsPath if local and ("\\" in base or PureWindowsPath(base).drive) else PurePosixPath
    return str(path(base) / suffix)


def location_role(step, field):
    # Version 2 also accepts the original workspace-to-device transfer format.
    if field == "source":
        return step.get("from_role") or step.get("workspace")
    return step["role"]


def check_links(doc, *, verify_paths=True):
    links = doc.get("path_links", [])
    if not isinstance(links, list) or len(links) > 288 or (links and doc["version"] != 2):
        _invalid("请使用版本 2 的目录关联。")
    if not links:
        return
    locations = {}
    local = {r["key"] for r in doc["roles"] if r["kind"] == "workspace"}
    for step in doc["steps"]:
        for name in ("cwd", "destination_dir", "produces", "source"):
            if name not in step or "{{" in step[name]:
                continue
            role = location_role(step, name)
            if not role:
                continue
            locations[f"{step['id']}.{name}"] = role, step[name]
    sources, targets = set(), set()
    for link in links:
        if (not isinstance(link, dict) or set(link) != {"source", "target", "suffix"}
                or not all(isinstance(v, str) for v in link.values())):
            _invalid("目录关联需要起点、目标和相对路径。")
        source, target, suffix = (link[k] for k in ("source", "target", "suffix"))
        if (source not in locations or target not in locations or not source.endswith((".cwd", ".destination_dir"))
                or locations[source][0] != locations[target][0]):
            _invalid("只能关联同一位置的目录与步骤路径，请检查设备与步骤。")
        if (len(suffix) > 4096 or "\\" in suffix or ":" in suffix or "{{" in suffix or "}}" in suffix
                or any(ord(c) < 32 for c in suffix)
                or (suffix and any(p in ("", ".", "..") for p in suffix.split("/")))
                or (not suffix and target.endswith((".produces", ".source")))):
            _invalid("请填写目录下的相对路径，不能包含上级目录或绝对路径。")
        if target in targets:
            _invalid("同一路径只能跟随一个目录。")
        sources.add(source)
        targets.add(target)
        if verify_paths:
            role, base = locations[source]
            if linked_path(base, suffix, local=role in local) != locations[target][1]:
                _invalid("关联后的目录与步骤不一致，请核对关联或改为独立路径。")
    if sources & targets:
        _invalid("请直接关联到起始目录，不支持循环或多级引用。")

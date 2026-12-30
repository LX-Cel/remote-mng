"""Project recipes are portable. Authority to use one is local and revision-bound."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import uuid
from pathlib import Path

from .errors import RemoteError
from .workflow_definition import MAX_DEFINITION
from .workflow_package import (open_project_file, parse_definition_json, read_project_script,
                               script_workspace, workspace_path)
from .workflow_run_config import edited_definition, normalize_settings


def reject(code, message, **details):
    raise RemoteError(code, message, {**details, "business_input": "not_sent"})


def digest(value):
    data = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def portable(definition, bindings):
    from .workflow_definition import REFERENCE
    from .workflow_run_config import path_fields
    from .workbench import _SENSITIVE
    from pathlib import PureWindowsPath
    local = {r["key"] for r in definition["roles"] if r["kind"] == "workspace"}

    def unsafe(value):
        if isinstance(value, dict):
            return any(unsafe(key) or unsafe(item) for key, item in value.items())
        if isinstance(value, list):
            return any(unsafe(item) for item in value)
        if isinstance(value, str):
            return (_SENSITIVE.search(REFERENCE.sub("", value).replace("\n", " ")) or
                    any(bindings.get(k) and bindings[k] in value for k in local))
        return False

    if unsafe(definition) or any(row["role"] in local and PureWindowsPath(row["value"]).anchor
                                 for row in path_fields(definition)):
        reject("recipe_review_required", "步骤含敏感内容或本机路径，请先人工核对。")


def recipe_path(project, suite):
    if not isinstance(suite, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", suite):
        reject("invalid_params", "验证方案名仅支持字母、数字、下划线和连字符。")
    return workspace_path(project) / ".remote-mng" / (suite + ".json")


def input_workspace(step):
    return step.get("from_role") or step.get("workspace")


def package_inputs(definition, attachments):
    local = {role["key"] for role in definition["roles"] if role["kind"] == "workspace"}
    return [step for step in definition["steps"] if step["kind"] == "transfer"
            and input_workspace(step) in local and "{{" not in step["source"] and step["source"] not in attachments]


def validate_chain(definition, mode):
    steps = definition["steps"]
    tests = [s for s in steps if s["kind"] == "test"]
    versions = [s for s in steps if s.get("verify_version_from")]
    uploads = [s for s in steps if s["kind"] == "transfer"]
    if mode == "deploy":
        if tests or not uploads or not versions:
            reject("deployment_suite_required", "部署方案需包含传包和运行版本回读。含测试的方案请使用 verify run。")
    elif mode != "verify" or not tests:
        reject("verification_suite_required", "上板验证需要配置交互测试。仅部署请使用 deploy。")
    # Only a chain of success dependencies proves that failure stops TI.
    # The validated DAG need not be stored in topological order.
    from functools import cache
    by_id = {s["id"]: s for s in steps}

    @cache
    def required(key):
        step = by_id[key]
        if step["when"] != "success":
            return set()
        return set(step["needs"]).union(*(required(dep) for dep in step["needs"]))

    covered = {uid for check in versions for uid in required(check["id"])}
    if (any(s["id"] not in covered for s in uploads)
            or any(s["kind"] != "remote" or s["verify_version_from"] not in required(s["id"]) for s in versions)
            or any(v["id"] not in required(t["id"]) for t in tests for v in versions)):
        reject("version_gate_required", "传包后必须先在设备回读并匹配运行版本，才能执行测试。")
    # Intermediate hops can stage a package. A final delivery needs a loader
    # action and a readback on that destination, not another build-host read.
    from .workflow_definition import REFERENCE
    for transfer in uploads:
        key, role = transfer["id"], transfer["role"]
        if any(other.get("from_role") == role and key in required(other["id"])
               and (reference := REFERENCE.fullmatch(other["source"]))
               and reference[1] == f"steps.{key}.output" for other in uploads):
            continue
        loaders = {s["id"] for s in steps if s["role"] == role and s["kind"] in {"remote", "job", "session"}
                   and not s.get("verify_version_from") and not s.get("capture_version")
                   and key in required(s["id"])}
        if not any(s["role"] == role and required(s["id"]).intersection(loaders)
                   and s["verify_version_from"] in required(key) for s in versions):
            reject("deployment_gate_required", "传输前须记录预期包版本，接收包的设备须成功加载后再回读运行版本。",
                   role=role, step_id=key)


def _recipe(project, suite):
    path = recipe_path(project, suite)
    if not path.exists():
        reject("suite_not_found", "项目中未找到验证方案。", suite=suite, next="project context")
    with open_project_file(path) as stream:
        data = stream.read(MAX_DEFINITION + 1)
    if len(data) > MAX_DEFINITION:
        reject("workflow_file_too_large", "验证方案文件超过大小限制。")
    definition = parse_definition_json(data)
    if definition["version"] != 2:
        reject("invalid_suite", "项目验证需要可按角色绑定的第二版工作流。")
    portable(definition, {})
    return definition


def script_hashes(definition, bindings, attachments):
    hashes = {}
    for name in definition["requires"]:
        source = attachments.get(name)
        if source is None:
            role = script_workspace(definition, name, bindings=bindings)
            source = read_project_script(bindings[role], name)
        hashes[name] = hashlib.sha256(source.encode("utf-8")).hexdigest()
    return hashes


def _role_actions(definition):
    """Tell clients what each device must support without disclosing any local binding in the recipe."""
    required = {r["key"]: set() for r in definition["roles"] if r["kind"] == "device"}
    actions = {"remote": "exec", "job": "job", "session": "session", "transfer": "upload", "test": "test"}
    for step in definition["steps"]:
        if step.get("from_role") in required:
            required[step["from_role"]].add("download")
        if step["role"] in required:
            if step["kind"] in actions:
                required[step["role"]].add(actions[step["kind"]])
            if step.get("produces"):
                required[step["role"]].add("download")
    return {role: sorted(names) for role, names in required.items()}


def _check_target(target):
    if not isinstance(target, str) or not 1 <= len(target) <= 80 or not target.isprintable() or target != target.strip():
        reject("invalid_params", "请指定本机板卡名称。")


def _binding_pin(project, review_token):
    # Keep the workflow executor and device transports on the manager side.
    from .workflow_execution import directory_identity

    return digest([directory_identity(Path(project)), review_token])


class BoardProjects:
    """Only a reviewed binding can enter the normal workflow runner."""

    def __init__(self, manager):
        self.manager = manager
        self.flows = manager.workflows
        self.db = self.flows.runner.db
        self.db.execute("""CREATE TABLE IF NOT EXISTS board_projects(
            project TEXT NOT NULL, suite TEXT NOT NULL, target TEXT NOT NULL,
            snapshot TEXT NOT NULL, preferred INTEGER NOT NULL,
            PRIMARY KEY(project,suite,target))""")
        self.db.commit()
        self.lock = asyncio.Lock()

    def _bindings(self, project, suite):
        rows = self.db.execute("""SELECT target,snapshot,preferred FROM board_projects
                               WHERE project=? AND suite=? ORDER BY target""", (os.path.normcase(project), suite))
        return {target: {**json.loads(raw), "target": target, "default": bool(preferred)}
                for target, raw, preferred in rows}

    async def context(self, project, suite=None):
        root = workspace_path(project)
        folder = root / ".remote-mng"
        names = []
        if folder.exists():
            workspace_path(str(folder))
            names = sorted(p.stem for p in folder.glob("*.json")
                           if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", p.stem))
        if suite is not None:
            names = [suite]
        if len(names) > 64:
            reject("invalid_params", "请指定一个验证方案。")
        suites = []
        for name in names:
            definition = await asyncio.to_thread(_recipe, project, name)
            rows = self._bindings(project, name)
            targets = []
            for target, row in rows.items():
                item = {"target": target, "default": row["default"], "workflow_id": row["id"],
                        "devices": row["devices"], "ready": False}
                try:
                    checked = await self._check(project, name, definition, row)
                    inputs = package_inputs(checked["definition"], {})
                    if len(inputs) == 1:
                        step = inputs[0]
                        item["artifact"] = {"name": Path(step["source"]).name,
                                            "workspace": checked["bindings"][input_workspace(step)]}
                    item["binding_generations"] = checked["binding_generations"]
                    labels = self.manager.lifecycle.names.labels()
                    titles = {k: labels[g] for k, g in checked["binding_generations"].items() if g in labels}
                    if titles:
                        item["device_display_names"] = titles
                    item["ready"] = True
                except RemoteError as exc:
                    # Resource contention is transient. Rebinding cannot release a run.
                    if exc.code == "board_busy" and (exc.details or {}).get("run_id"):
                        item.update(reason=exc.code, next="verify resume", run_id=exc.details["run_id"])
                    else:
                        item.update(reason=exc.code, next="project bind")
                targets.append(item)
            tests = [s["test"] for s in definition["steps"] if s["kind"] == "test"]
            suites.append({"suite": name, "name": definition["name"], "roles": definition["roles"],
                           "sha256": digest(definition), "targets": targets, "role_actions": _role_actions(definition),
                           "mode": "verify" if tests else "deploy", "tests": tests})
        modes = {s["mode"] for s in suites if any(t["ready"] for t in s["targets"])}
        busy = any(t.get("reason") == "board_busy" for s in suites for t in s["targets"])
        if modes:
            next_action = "verify run" if "verify" in modes else "deploy"
        elif busy:
            next_action = "verify resume"
        else:
            next_action = "project bind" if suites else "project init"
        return {"suites": suites, "next": next_action}

    async def _prepare(self, project, suite, target, definition, settings):
        from .workflow_execution import directory_identity

        mode = "verify" if any(step["kind"] == "test" for step in definition["steps"]) else "deploy"
        validate_chain(definition, mode)
        _check_target(target)
        root = workspace_path(project)
        settings = normalize_settings(settings)
        bindings = dict(settings.get("bindings", {}))
        devices = [r["key"] for r in definition["roles"] if r["kind"] == "device"]
        if not devices:
            reject("invalid_suite", "验证方案缺少设备角色。")
        for role in definition["roles"]:
            if role["kind"] == "workspace":
                bindings.setdefault(role["key"], str(root))
        if len(devices) == 1:
            bindings.setdefault(devices[0], target)
        missing = [key for key in devices if key not in bindings]
        if missing:
            reject("workflow_binding_required", "请补齐设备角色。", missing_roles=missing)
        edited, config = edited_definition({"definition": definition, "bindings": bindings}, settings, {})
        self.flows._check_run_config(config)
        generations = {key: self.manager.target_check_binding(bindings[key], reconcile=False)["target_generation"]
                       for key in devices}
        expected = settings.get("expected_target_generations", {})
        if any(generations.get(key) != value for key, value in expected.items()):
            reject("target_binding_changed", "设备身份已变化，请重新核对。")
        # The preview doesn't create, import or modify any library item.
        record = {"id": "preview", "revision": 1, "definition": edited, "bindings": bindings,
                  "binding_generations": generations}
        preview = self.flows.runner.preflight(record, for_binding=True)
        scripts = await asyncio.to_thread(script_hashes, edited, bindings, {})
        scope = [os.path.normcase(project), directory_identity(root), suite, target, digest(definition),
                 preview["review_token"], scripts]
        return record, preview, scripts, digest(scope)

    async def bind(self, project, suite, target, settings=None, review_token=None, default=False):
        if type(default) is not bool:
            reject("invalid_params", "请确认是否设置为默认板卡。")
        definition = await asyncio.to_thread(_recipe, project, suite)
        _check_target(target)
        rows = self._bindings(project, suite)
        old = rows.get(target)
        # Reuse local role choices when reviewing a revised suite. An explicit
        # mapping always wins. Never infer a board from a similarly named suite.
        settings = normalize_settings(settings)
        if old:
            known = {r["key"] for r in definition["roles"]}
            previous = old["settings"].get("bindings", {})
            settings["bindings"] = {**{k: v for k, v in previous.items() if k in known},
                                    **settings.get("bindings", {})}
            if old["sha256"] == digest(definition):
                for key in ("paths", "arguments", "test_parameters", "path_links"):
                    if key in old["settings"]:
                        settings.setdefault(key, old["settings"][key])
        record, preview, scripts, token = await self._prepare(project, suite, target, definition, settings)
        current = next((k for k, v in rows.items() if v["default"]), None)
        token = digest([token, default, old, current])
        devices = {k: record["bindings"][k] for k in record["binding_generations"]}
        if review_token is None:
            return {"state": "preview", "suite": suite, "target": target, "devices": devices,
                    "steps": preview["steps"], "scripts": scripts, "review_token": token,
                    "replaces": old["devices"] if old else None, "previous_default": current,
                    "next": "project bind --review-token"}
        if token != review_token:
            reject("workflow_review_changed", "项目、设备或本机绑定已变化，请重新预览。")
        async with self.lock:
            if self._bindings(project, suite) != rows:
                reject("workflow_review_changed", "本机绑定已变化，请重新预览。")
            # Each project revision shares one history across its boards.
            key = digest([os.path.normcase(project), suite, definition])
            title = f"{definition['name'][:68]} · {suite[:12]} · {key[:10]}"
            local = {**definition, "name": title}
            flow = await self._library_copy(local, rows, digest(definition), key)
            row = {"id": flow["id"], "revision": flow["revision"], "settings": settings or {},
                   "devices": devices, "sha256": digest(definition), "scripts": scripts,
                   "pin": _binding_pin(project, preview["review_token"]),
                   "scope_pin": _binding_pin(project, preview["binding_token"])}
            preferred = default or current == target
            with self.db:
                if default:
                    self.db.execute("UPDATE board_projects SET preferred=0 WHERE project=? AND suite=?",
                                    (os.path.normcase(project), suite))
                self.db.execute("INSERT OR REPLACE INTO board_projects VALUES(?,?,?,?,?)",
                                (os.path.normcase(project), suite, target, json.dumps(row), int(preferred)))
        return {"state": "bound", "suite": suite, "target": target, "devices": devices,
                "workflow_id": flow["id"], "default": preferred, "next": "verify run"}

    async def _library_copy(self, definition, rows, recipe_sha, key):
        # A deleted or independently edited copy belongs to the developer.
        # Rebinding after review must never overwrite it or revive its old ID.
        ids = {r["id"] for r in rows.values() if r["sha256"] == recipe_sha}
        for flow_id in sorted(ids):
            try:
                existing = await self.flows._reviewed(flow_id, 1)
            except RemoteError as exc:
                if exc.code not in {"workflow_not_found", "workflow_conflict"}:
                    raise
            else:
                if {**existing["definition"], "name": definition["name"]} == definition:
                    return existing
        if ids:
            key = digest([key, sorted(ids)])
        try:
            copy = await self.flows.call("save", {"definition": definition, "request_id": "project-" + key})
            if copy["revision"] == 1 and copy["definition"] == definition:
                return copy
        except RemoteError as exc:
            if exc.code not in {"workflow_name_conflict", "workflow_not_found"}:
                raise
        name = definition["name"][:88] + " · " + uuid.uuid4().hex[:8]
        return await self.flows.call("save", {"definition": {**definition, "name": name}})

    async def _check(self, project, suite, definition, row):
        if digest(definition) != row["sha256"]:
            reject("suite_changed", "项目验证方案有变更，请重新预览后绑定。", next="project bind")
        record, preview, scripts, _ = await self._prepare(project, suite, row["target"], definition, row["settings"])
        scope_pin = _binding_pin(project, preview["binding_token"])
        # Old bindings can acquire the narrower pin only after *all* original
        # checks match. Keep their original pin intact for a previous version.
        legacy = "scope_pin" not in row
        matches = (_binding_pin(project, preview["review_token"]) == row["pin"] if legacy
                   else scope_pin == row["scope_pin"])
        if not matches or row["scripts"] != scripts:
            reject("project_binding_changed", "设备、目录、测试配置或脚本已变化，请核对后重新绑定。",
                   next="project bind")
        flow = await self.flows._reviewed(row["id"], row["revision"])
        if legacy:
            with self.db:
                self.db.execute("""UPDATE board_projects SET snapshot=json_set(snapshot, '$.scope_pin', ?)
                                    WHERE project=? AND suite=? AND target=?
                                    AND json_extract(snapshot, '$.pin')=?
                                    AND json_type(snapshot, '$.scope_pin') IS NULL""",
                                (scope_pin, os.path.normcase(project), suite, row["target"], row["pin"]))
        record.update(id=flow["id"], revision=flow["revision"])
        return record

    async def select(self, project, suite=None, target=None):
        if suite is None:
            names = [row["suite"] for row in (await self.context(project))["suites"]]
            if len(names) != 1:
                reject("suite_selection_required", "请选择验证方案。", suites=names, next="project context")
            suite = names[0]
        definition = await asyncio.to_thread(_recipe, project, suite)
        rows = self._bindings(project, suite)
        if target is None:
            target = next((k for k, v in rows.items() if v["default"]), None)
            if target is None and len(rows) == 1:
                target = next(iter(rows))
            if target is None and rows:
                reject("target_selection_required", "请选择板卡。", targets=list(rows))
        if target is not None:
            _check_target(target)
        if target not in rows:
            reject("project_binding_required", "请先核对本机的设备角色。", suite=suite, target=target,
                   roles=definition["roles"], next="project bind")
        row = rows[target]
        record = await self._check(project, suite, definition, row)
        return record, {"suite": suite, "target": target, "scripts": row["scripts"], "source": "project",
                        "series": digest([os.path.normcase(project), suite]),
                        "recipe_sha256": row["sha256"]}, {}

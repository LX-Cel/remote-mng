"""Local, named run settings. No saved environment is part of a portable workflow."""
from __future__ import annotations

import asyncio
import json
import unicodedata
import uuid

from .errors import RemoteError
from .workflow_run_config import normalize_settings, settings_snapshot


def _name(value):
    if isinstance(value, str):
        name = unicodedata.normalize("NFC", value.strip())
        if name == "原始位置":
            raise RemoteError("invalid_environment_name", "“原始位置”表示工作流原有的绑定，请换一个环境名称。")
        if 1 <= len(name) <= 80 and name.isprintable():
            return name
    raise RemoteError("invalid_environment_name", "运行环境名称需要 1 到 80 个可显示字符。")


def _get(db, workflow_id, environment_id):
    if not isinstance(environment_id, str) or not 1 <= len(environment_id) <= 160:
        raise RemoteError("invalid_params", "请选择运行环境。")
    row = db.execute("SELECT * FROM workflow_environments WHERE workflow_id=? AND id=?",
                     (workflow_id, environment_id)).fetchone()
    if not row:
        raise RemoteError("workflow_environment_not_found", "当前工作流没有这个运行环境，请刷新列表。")
    return row


class WorkflowEnvironments:
    """An independent revision protects the list, while each item pins an exact workflow."""

    def __init__(self, workflows):
        self.workflows = workflows
        self.library = workflows.library

    def _snapshot(self, db, id):
        revision = self.library._read(db, id)["revision"]
        meta = db.execute("SELECT revision,default_id FROM workflow_environment_lists WHERE workflow_id=?",
                          (id,)).fetchone()
        rows = db.execute("SELECT id,name,revision FROM workflow_environments WHERE workflow_id=? ORDER BY name_key",
                          (id,))
        return {"id": id, "revision": revision, "environment_revision": meta["revision"] if meta else 0,
                "default_environment_id": meta["default_id"] if meta else None,
                "environments": [dict(row, stale=row["revision"] != revision) for row in rows]}

    def listing(self, id):
        with self.library._connection() as db:
            db.execute("BEGIN")
            return self._snapshot(db, id)

    def _read(self, id, revision, environment_id):
        with self.library._connection() as db:
            db.execute("BEGIN")
            flow = self.library._read(db, id)
            self.library._revision(flow, revision)
            row = _get(db, id, environment_id)
            return row["name"], row["revision"], json.loads(row["snapshot"]), self.library._view(flow)

    async def resolve(self, id, revision, environment_id, review_only=False):
        if type(review_only) is not bool:
            raise RemoteError("invalid_params", "请确认是否只查看已保存的运行环境。")
        name, saved_revision, saved, record = await asyncio.to_thread(self._read, id, revision, environment_id)
        settings = saved["run_settings"]
        result = {"id": id, "revision": revision, "environment_id": environment_id, "name": name,
                  "run_settings": settings}
        stale = revision != saved_revision
        if review_only:
            # A read-only comparison grants no permission to run or rebind the saved environment.
            try:
                can_reuse = self._prepare(record, settings) == saved
            except RemoteError:
                can_reuse = False
            return {**result, "review_only": True, "saved_revision": saved_revision,
                    "stale": stale, "can_reuse": can_reuse}
        if stale:
            raise RemoteError("workflow_environment_stale", "工作流已修改，请核对当前步骤和路径后另存运行环境。")
        context = self.workflows.runner.locations(record["definition"], settings["bindings"],
                                                  settings["expected_target_generations"])
        if context["devices"] != saved["devices"]:
            raise RemoteError("target_binding_changed", "运行环境中的设备配置已变化，请核对设备后另存运行环境。")
        if context["workspaces"] != saved["workspaces"]:
            raise RemoteError("workflow_environment_stale", "运行环境中的项目目录已被替换，请重新核对。")
        return result

    def _prepare(self, record, settings):
        record, config = self.workflows._run_config(record, normalize_settings(settings))
        self.workflows._check_run_config(config)
        context = self.workflows.runner.locations(record["definition"], record["bindings"],
                                                  record["binding_generations"])
        settings = settings_snapshot(record["definition"], context["bindings"], context["devices"])
        # A new command may accept the very same settings as the old one. Pin effective
        # steps and bundled scripts, ignoring edits to names, labels and descriptions.
        structure = {k: v for k, v in record["definition"].items() if k not in {"name", "description"}}
        for field in ("roles", "steps"):
            structure[field] = [{k: v for k, v in item.items() if k != "label"} for item in structure[field]]
        return {"run_settings": settings, "devices": context["devices"], "workspaces": context["workspaces"],
                "structure": self.library._intent_digest([structure, record["attachments"]])}

    def _receipt(self, db, params, digest):
        row = db.execute("SELECT intent,environment_id FROM workflow_environment_requests WHERE request_id=?",
                         (params["request_id"],)).fetchone()
        if row is not None:
            if row["intent"] != digest:
                raise RemoteError("request_conflict", "这个请求编号已用于其他运行环境操作。")
            return {**self._snapshot(db, params["id"]), "environment_id": row["environment_id"]}

    def _check(self, db, params, digest):
        replay = self._receipt(db, params, digest)
        if replay:
            return replay
        self.library._revision(self.library._read(db, params["id"]), params["revision"])
        meta = db.execute("SELECT revision FROM workflow_environment_lists WHERE workflow_id=?",
                          (params["id"],)).fetchone()
        if (meta["revision"] if meta else 0) != params["environment_revision"]:
            raise RemoteError("workflow_environment_conflict", "运行环境列表已更新，请刷新后重试。")
        return None

    def _check_before_preparing(self, params, digest):
        with self.library._connection() as db:
            db.execute("BEGIN")
            return self._check(db, params, digest)

    def _commit(self, action, params, digest, snapshot):
        id, environment_id = params["id"], params.get("environment_id")
        with self.library._connection(write=True) as db:
            replay = self._check(db, params, digest)
            if replay:
                return replay
            current = db.execute("SELECT default_id FROM workflow_environment_lists WHERE workflow_id=?",
                                 (id,)).fetchone()
            default = current["default_id"] if current else None
            if action == "environment-save":
                name = params["name"]
                key = name.casefold()
                if db.execute("SELECT 1 FROM workflow_environments WHERE workflow_id=? AND name_key=?",
                              (id, key)).fetchone():
                    raise RemoteError("workflow_environment_name_exists", "已有同名运行环境，请换一个名称。")
                environment_id = uuid.uuid4().hex
                db.execute("INSERT INTO workflow_environments VALUES (?,?,?,?,?,?)",
                           (environment_id, id, name, key, params["revision"], snapshot))
                if params.get("make_default"):
                    default = environment_id
            elif action == "environment-default":
                if environment_id is not None:
                    _get(db, id, environment_id)
                default = environment_id
            else:
                _get(db, id, environment_id)
                db.execute("DELETE FROM workflow_environments WHERE workflow_id=? AND id=?", (id, environment_id))
                if environment_id == default:
                    default = None
            db.execute("""INSERT INTO workflow_environment_lists VALUES (?,1,?)
                          ON CONFLICT(workflow_id) DO UPDATE SET revision=revision+1, default_id=excluded.default_id""",
                       (id, default))
            db.execute("INSERT INTO workflow_environment_requests VALUES (?,?,?)",
                       (params["request_id"], digest, environment_id))
            return {**self._snapshot(db, id), "environment_id": environment_id}

    async def mutate(self, action, params):
        self.library._check_request_id(params["request_id"])
        if type(params["environment_revision"]) is not int or params["environment_revision"] < 0:
            raise RemoteError("invalid_params", "请提供运行环境列表的当前版本。")
        if action == "environment-save":
            if type(params.get("make_default", False)) is not bool or not isinstance(params["run_settings"], dict):
                raise RemoteError("invalid_params", "请提供本次运行配置，并确认是否设为默认环境。")
            params = {**params, "name": _name(params["name"]), "make_default": params.get("make_default", False)}
        digest = self.library._intent_digest([action, params])
        # A repeat after a lost response must work even after an edit or a device removal.
        # Prepare locations outside the write transaction, then recheck both revisions under lock.
        snapshot = None
        if action == "environment-save" or (action == "environment-default" and params["environment_id"] is not None):
            replay = await asyncio.to_thread(self._check_before_preparing, params, digest)
            if replay:
                return replay
            if action == "environment-save":
                record = await self.workflows._reviewed(params["id"], params["revision"])
                snapshot = json.dumps(self._prepare(record, params["run_settings"]), ensure_ascii=False, allow_nan=False)
            else:
                await self.resolve(params["id"], params["revision"], params["environment_id"])
        return await asyncio.to_thread(self._commit, action, params, digest, snapshot)

"""Private workflow definitions, recipient bindings and reviewed portable package imports."""
from __future__ import annotations

import base64
from contextlib import closing, contextmanager
import json
from pathlib import Path
import re
import sqlite3
import time
import uuid

from .errors import RemoteError
from .workflow_definition import validate_definition, windows_reserved_name
from .workflow_package import (
    MAX_SCRIPTS, bound_workspace, decode_package, package_bytes, read_project_script, script_info, script_workspace,
    sha256,
)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _attachments(scripts):
    return [script_info(path, content.encode("utf-8")) for path, content in scripts.items()]


def _filename(name, zipped):
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", name).rstrip(" .")[:80].rstrip(" .") or "workflow"
    if windows_reserved_name(stem):
        stem = "workflow-" + stem
    return stem + (".rmg-flow.zip" if zipped else ".rmg-flow.json")


class WorkflowLibrary:
    def __init__(self, home):
        home = Path(home)
        home.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.path = home / "state.sqlite3"
        with self._connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS workflow_library (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, revision INTEGER NOT NULL,
                    definition TEXT NOT NULL, bindings TEXT NOT NULL, generations TEXT NOT NULL,
                    scripts TEXT NOT NULL, updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS workflow_library_requests (
                    request_id TEXT PRIMARY KEY, intent TEXT NOT NULL, workflow_id TEXT NOT NULL,
                    revision INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS workflow_library_updated ON workflow_library(updated DESC, id);
            """)

    @contextmanager
    def _connection(self, *, write=False):
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db

    @staticmethod
    def _read(db, id):
        if not isinstance(id, str):
            raise RemoteError("invalid_workflow", "工作流编号无效。")
        row = db.execute("SELECT * FROM workflow_library WHERE id=?", (id,)).fetchone()
        if row is None:
            raise RemoteError("workflow_not_found", "找不到这个工作流。")
        return row

    @staticmethod
    def _view(row):
        return {"id": row["id"], "name": row["name"], "revision": row["revision"],
                "definition": json.loads(row["definition"]), "bindings": json.loads(row["bindings"]),
                "binding_generations": json.loads(row["generations"]),
                "attachments": _attachments(json.loads(row["scripts"]))}

    @staticmethod
    def _revision(row, expected):
        if type(expected) is not int or row["revision"] != expected:
            raise RemoteError("workflow_revision_conflict", "工作流或绑定已修改，请重新读取再操作。",
                              {"id": row["id"], "revision": row["revision"]})

    @staticmethod
    def _check_request_id(request_id):
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", request_id):
            raise RemoteError("invalid_request_id", "请提供 1 至 128 字符的稳定请求编号。")

    @staticmethod
    def _receipt(db, request_id, digest):
        receipt = db.execute("SELECT * FROM workflow_library_requests WHERE request_id=?", (request_id,)).fetchone()
        if receipt and digest != receipt["intent"]:
            raise RemoteError("request_conflict", "同一请求编号已用于其他工作流操作。")
        return receipt

    @staticmethod
    def _intent_digest(intent):
        try:
            return sha256(_json(intent).encode("utf-8"))
        except (UnicodeError, ValueError, TypeError):
            raise RemoteError("invalid_params", "工作流操作的参数必须是有效的 UTF-8 JSON。") from None

    def _mutate(self, request_id, intent, update):
        digest = self._intent_digest(intent)
        if request_id is not None:
            self._check_request_id(request_id)
        with self._connection(write=True) as db:
            if request_id:
                receipt = self._receipt(db, request_id, digest)
                if receipt:
                    return {**self._view(self._read(db, receipt["workflow_id"])), "duplicate": True,
                            "request_revision": receipt["revision"]}
            try:
                id = update(db)
            except sqlite3.IntegrityError as exc:
                if "workflow_library.name" in str(exc):
                    raise RemoteError("workflow_name_conflict", "已有同名工作流，请换一个名称。") from None
                raise
            result = self._view(self._read(db, id))
            if request_id:
                db.execute("INSERT INTO workflow_library_requests VALUES (?,?,?,?)",
                           (request_id, digest, id, result["revision"]))
            return result

    def list(self, offset=0, limit=100, summary=False, query=""):
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 500:
            raise RemoteError("invalid_params", "工作流列表分页范围无效。")
        if type(summary) is not bool or not isinstance(query, str) or len(query) > 160:
            raise RemoteError("invalid_params", "工作流搜索条件无效。")
        devices = """SELECT DISTINCT binding.value
                     FROM json_each(flow.definition,'$.roles') AS role
                     JOIN json_each(flow.bindings) AS binding ON binding.key=json_extract(role.value,'$.key')
                     WHERE json_extract(role.value,'$.kind')='device'"""
        query = query.strip().casefold()
        search = (f"WHERE instr(casefold(flow.name),?) OR EXISTS "
                  f"(SELECT 1 FROM ({devices}) WHERE instr(casefold(value),?))") if query else ""
        terms = (query, query) if query else ()
        with self._connection() as db:
            if query:
                db.create_function("casefold", 1, str.casefold, deterministic=True)
            db.execute("BEGIN")
            count = db.execute(f"SELECT count(*) FROM workflow_library AS flow {search}", terms).fetchone()[0]
            fields = """flow.id,flow.name,flow.revision,json_extract(flow.definition,'$.description') AS description,
                        json_array_length(flow.definition,'$.steps') AS step_count"""
            if summary:
                fields += f", (SELECT json_group_array(value) FROM ({devices})) AS devices"
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workflow_runs'").fetchone():
                    fields += """, (SELECT json_object('id',run.id,'state',run.state)
                                     FROM workflow_runs AS run WHERE run.workflow_id=flow.id
                                     ORDER BY run.created_at DESC,run.id LIMIT 1) AS latest_run"""
            rows = [dict(row) for row in db.execute(
                f"SELECT {fields} FROM workflow_library AS flow {search} ORDER BY flow.updated DESC,flow.id LIMIT ? OFFSET ?",
                (*terms, limit, offset))]
            if summary:
                for row in rows:
                    row["devices"] = json.loads(row["devices"])
                    row["latest_run"] = json.loads(row.get("latest_run") or "null")
            return {"workflows": rows, "total": count, "offset": offset}

    def get(self, id):
        with self._connection() as db:
            return self._view(self._read(db, id))

    def delete(self, id, revision, request_id):
        self._check_request_id(request_id)
        digest = self._intent_digest(["delete", id, revision])
        result = {"id": id, "revision": revision, "deleted": True}
        with self._connection(write=True) as db:
            if self._receipt(db, request_id, digest):
                return result
            row = self._read(db, id)
            self._revision(row, revision)
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workflow_runs'").fetchone():
                active = db.execute("""
                    SELECT id AS run_id,state FROM workflow_runs
                    WHERE workflow_id=? AND state IN ('running','waiting')
                    ORDER BY created_at DESC,id LIMIT 1
                """, (id,)).fetchone()
                if active:
                    raise RemoteError("workflow_in_use", "工作流还有进行中的运行，请先处理该运行。", dict(active))
            db.execute("DELETE FROM workflow_library WHERE id=?", (id,))
            db.execute("INSERT INTO workflow_library_requests VALUES (?,?,?,?)", (request_id, digest, id, revision))
        return result

    def attachments(self, id, revision):
        with self._connection() as db:
            row = self._read(db, id)
            self._revision(row, revision)
            return json.loads(row["scripts"])

    @staticmethod
    def _insert(db, definition, scripts):
        id = "wf-" + uuid.uuid4().hex
        db.execute("INSERT INTO workflow_library VALUES (?,?,1,?,'{}','{}',?,?)",
                   (id, definition["name"], _json(definition), _json(scripts), time.time()))
        return id

    def save(self, definition, id=None, revision=None, request_id=None):
        validate_definition(definition)

        def update(db):
            if id is None:
                if revision is not None:
                    raise RemoteError("invalid_revision", "新建工作流时无需填写修订号。")
                return self._insert(db, definition, {})
            row = self._read(db, id)
            self._revision(row, revision)
            old = json.loads(row["definition"])
            old_roles = {r["key"]: r["kind"] for r in old["roles"]}
            unchanged = {r["key"] for r in definition["roles"] if old_roles.get(r["key"]) == r["kind"]}
            bindings = {k: v for k, v in json.loads(row["bindings"]).items() if k in unchanged}
            generations = {k: v for k, v in json.loads(row["generations"]).items() if k in bindings}
            scripts = {k: v for k, v in json.loads(row["scripts"]).items() if k in definition["requires"]}
            db.execute("""UPDATE workflow_library SET name=?,definition=?,bindings=?,generations=?,scripts=?,
                          revision=revision+1,updated=? WHERE id=?""",
                       (definition["name"], _json(definition), _json(bindings), _json(generations), _json(scripts),
                        time.time(), id))
            return id

        return self._mutate(request_id, ["save", id, revision, definition], update)

    def bind(self, id, bindings, revision, *, target_generations=None, request_id=None):
        if not isinstance(bindings, dict) or not isinstance(target_generations or {}, dict):
            raise RemoteError("invalid_workflow_binding", "请按工作流声明的绑定位置提供设备或项目目录。")

        def update(db):
            row = self._read(db, id)
            self._revision(row, revision)
            roles = {item["key"]: item for item in json.loads(row["definition"])["roles"]}
            if not bindings.keys() <= roles.keys():
                raise RemoteError("invalid_workflow_binding", "绑定位置不在工作流定义中。")
            checked = {}
            for key, value in bindings.items():
                if value == "":
                    continue
                if roles[key]["kind"] == "workspace":
                    checked[key] = str(bound_workspace(roles[key], value))
                elif isinstance(value, str) and re.fullmatch(r"[\w.-]{1,80}", value):
                    checked[key] = value
                else:
                    raise RemoteError("invalid_workflow_binding", "设备位置需要本机已配置的设备别名。")
            generations = target_generations or {}
            if not all(k in checked and roles[k]["kind"] == "device" and isinstance(v, (str, int))
                       for k, v in generations.items()):
                raise RemoteError("invalid_workflow_binding", "设备身份与选定位置不匹配。")
            if checked != json.loads(row["bindings"]) or generations != json.loads(row["generations"]):
                db.execute("""UPDATE workflow_library SET bindings=?, generations=?, revision=revision+1,updated=?
                              WHERE id=?""", (_json(checked), _json(generations), time.time(), id))
            return id

        return self._mutate(request_id, ["bind", id, revision, bindings, target_generations or {}], update)

    def export(self, id, scripts=None, workspace_role=None, revision=None):
        with self._connection() as db:
            row = self._read(db, id)
        if revision is not None:
            self._revision(row, revision)
        definition = json.loads(row["definition"])
        attached = json.loads(row["scripts"])
        paths = [] if scripts is None else scripts
        if (not isinstance(paths, list) or len(paths) > 48
                or any(not isinstance(p, str) or p not in definition["requires"] for p in paths)
                or len(set(paths)) != len(paths)):
            raise RemoteError("invalid_workflow_package", "请选择工作流声明的脚本，每个脚本只能选择一次。")
        bindings = json.loads(row["bindings"])
        selected = {}
        info = []
        size = 0
        for path in paths:
            bundled = path in attached
            if bundled:
                selected[path] = attached[path]
                source = {"source": "attachment"}
            else:
                role = script_workspace(definition, path, workspace_role, bindings=bindings)
                if role not in bindings:
                    raise RemoteError("workflow_workspace_required", f"请先绑定提供 {path} 的项目目录。")
                selected[path] = read_project_script(bindings[role], path)
                source = {"source": "workspace", "workspace_role": role}
            data = selected[path].encode("utf-8")
            size += len(data)
            if size > MAX_SCRIPTS:
                raise RemoteError("invalid_workflow_package", "所选脚本总计不能超过 512 KiB。")
            info.append({**script_info(path, data), **source})
        raw = package_bytes(definition, selected)
        return {"name": _filename(definition["name"], bool(selected)), "size": len(raw), "sha256": sha256(raw),
                "scripts": info, "content_b64": base64.b64encode(raw).decode("ascii")}

    @staticmethod
    def preview_import(content_b64):
        definition, scripts, digest = decode_package(content_b64)
        return {"name": definition["name"], "definition": definition, "sha256": digest,
                "scripts": [{**meta, "content": scripts[meta["path"]]} for meta in _attachments(scripts)],
                "missing": [path for path in definition["requires"] if path not in scripts]}

    def import_copy(self, content_b64, sha256, request_id):
        definition, scripts, digest = decode_package(content_b64)
        if not request_id:
            raise RemoteError("invalid_request_id", "请为本次导入提供请求编号。")
        if sha256 != digest:
            raise RemoteError("workflow_import_changed", "文件与预览不一致，请重新预览。")

        def update(db):
            base = definition["name"]
            name = base
            suffix = 1
            while db.execute("SELECT 1 FROM workflow_library WHERE name=?", (name,)).fetchone():
                label = "（副本）" if suffix == 1 else f"（副本 {suffix}）"
                name = base[:100 - len(label)] + label
                suffix += 1
            return self._insert(db, {**definition, "name": name}, scripts)

        return self._mutate(request_id, ["import", digest], update)

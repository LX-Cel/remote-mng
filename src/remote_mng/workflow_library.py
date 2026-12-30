"""Private workflow definitions, recipient bindings and reviewed portable package imports."""
from __future__ import annotations

import base64
from contextlib import closing, contextmanager
import json
import math
from pathlib import Path
import re
import sqlite3
import time
import unicodedata
import uuid

from .errors import RemoteError
from .workflow_definition import validate_definition, validate_draft, windows_reserved_name
from .workflow_package import (
    MAX_SCRIPTS, bound_workspace, decode_package, package_bytes, read_project_script, script_info, script_workspace,
    sha256,
)


_GROUPS_JOIN = """
    LEFT JOIN workflow_group_members AS member ON member.workflow_id=flow.id
    LEFT JOIN workflow_groups AS grp ON grp.id=member.group_id
"""


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _next_updated(db):
    # The caller holds BEGIN IMMEDIATE. Use the indexed maximum so two saves
    # on the same clock tick still sort in commit order across connections.
    latest = db.execute("SELECT max(updated) FROM workflow_library").fetchone()[0]
    now = time.time()
    return now if latest is None or now > latest else math.nextafter(latest, math.inf)


def _attachments(scripts):
    return [script_info(path, content.encode("utf-8")) for path, content in scripts.items()]


def _filename(name, zipped):
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", name).rstrip(" .")[:80].rstrip(" .") or "workflow"
    if windows_reserved_name(stem):
        stem = "workflow-" + stem
    return stem + (".rmg-flow.zip" if zipped else ".rmg-flow.json")


def _group_name(value):
    if isinstance(value, str):
        name = unicodedata.normalize("NFC", value.strip())
        if name == "未分组":
            raise RemoteError("invalid_group_name", "“未分组”用于显示尚未归类的工作流，请使用其他组名。")
        if 1 <= len(name) <= 80 and name.isprintable():
            return name
    raise RemoteError("invalid_group_name", "组名需要 1 到 80 个可显示字符。")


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
                CREATE TABLE IF NOT EXISTS workflow_environments (
                    id TEXT PRIMARY KEY, workflow_id TEXT NOT NULL REFERENCES workflow_library(id),
                    name TEXT NOT NULL, name_key TEXT NOT NULL, revision INTEGER NOT NULL,
                    snapshot TEXT NOT NULL, UNIQUE (workflow_id, name_key));
                CREATE TABLE IF NOT EXISTS workflow_environment_lists (
                    workflow_id TEXT PRIMARY KEY REFERENCES workflow_library(id),
                    revision INTEGER NOT NULL, default_id TEXT);
                CREATE TABLE IF NOT EXISTS workflow_environment_requests (
                    request_id TEXT PRIMARY KEY, intent TEXT NOT NULL, environment_id TEXT);
                CREATE TRIGGER IF NOT EXISTS workflow_environment_cleanup
                    BEFORE DELETE ON workflow_library
                    BEGIN
                        DELETE FROM workflow_environments WHERE workflow_id=OLD.id;
                        DELETE FROM workflow_environment_lists WHERE workflow_id=OLD.id;
                    END;
                CREATE TABLE IF NOT EXISTS workflow_groups (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE);
                CREATE TABLE IF NOT EXISTS workflow_group_members (
                    workflow_id TEXT PRIMARY KEY REFERENCES workflow_library(id),
                    group_id TEXT NOT NULL REFERENCES workflow_groups(id));
                CREATE INDEX IF NOT EXISTS workflow_group_members_by_group ON workflow_group_members(group_id);
                CREATE TABLE IF NOT EXISTS workflow_group_revision (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), revision INTEGER NOT NULL);
                INSERT OR IGNORE INTO workflow_group_revision VALUES (1, 0);
                CREATE TABLE IF NOT EXISTS workflow_group_requests (
                    request_id TEXT PRIMARY KEY, intent TEXT NOT NULL, group_id TEXT);
                CREATE TRIGGER IF NOT EXISTS workflow_group_remove_member
                    AFTER DELETE ON workflow_library
                    WHEN EXISTS (SELECT 1 FROM workflow_group_members WHERE workflow_id=OLD.id)
                    BEGIN
                        DELETE FROM workflow_group_members WHERE workflow_id=OLD.id;
                        UPDATE workflow_group_revision SET revision=revision+1 WHERE singleton=1;
                    END;
            """)

    @contextmanager
    def _connection(self, *, write=False):
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db

    @staticmethod
    def _read(db, id):
        if not isinstance(id, str):
            raise RemoteError("invalid_workflow", "工作流编号无效。")
        row = db.execute(
            f"SELECT flow.*,grp.id AS group_id,grp.name AS group_name FROM workflow_library AS flow {_GROUPS_JOIN} "
            "WHERE flow.id=?", (id,)).fetchone()
        if row is None:
            raise RemoteError("workflow_not_found", "找不到这个工作流。")
        return row

    @staticmethod
    def _view(row):
        return {"id": row["id"], "name": row["name"], "revision": row["revision"],
                "group_id": row["group_id"], "group_name": row["group_name"],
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

    def change_get(self, request_id, scope="library"):
        """Read an original change receipt even if the affected object has since disappeared."""
        self._check_request_id(request_id)
        queries = {
            "library": "SELECT workflow_id, revision FROM workflow_library_requests WHERE request_id=?",
            "environment": "SELECT environment_id FROM workflow_environment_requests WHERE request_id=?",
            "group": "SELECT group_id FROM workflow_group_requests WHERE request_id=?",
        }
        if not isinstance(scope, str) or scope not in queries:
            raise RemoteError("invalid_params", "请选择任务库、运行环境或分组。")
        with self._connection() as db:
            row = db.execute(queries[scope], (request_id,)).fetchone()
        if row is None:
            raise RemoteError("workflow_change_not_found", "未找到这次变更的回执。请核对请求编号和范围，不要自动重发。")
        return {"request_id": request_id, "scope": scope, "state": "recorded", **dict(row)}

    @staticmethod
    def _directory_names(item, bindings, generations, names):
        # Only reviewed generations can contribute a title. A reused alias
        # must never make a stale environment look bound to its replacement.
        titles = {bindings[key]: names[generation] for key, generation in generations.items()
                  if generation in names and bindings.get(key) in item["devices"]}
        if titles:
            item["target_display_names"] = titles

    def list(self, offset=0, limit=100, summary=False, query="", *, display_names=None):
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 500:
            raise RemoteError("invalid_params", "工作流列表分页范围无效。")
        if type(summary) is not bool or not isinstance(query, str) or len(query) > 160:
            raise RemoteError("invalid_params", "工作流搜索条件无效。")
        devices = """SELECT DISTINCT binding.value
                     FROM json_each(flow.definition,'$.roles') AS role
                     JOIN json_each(flow.bindings) AS binding ON binding.key=json_extract(role.value,'$.key')
                     WHERE json_extract(role.value,'$.kind')='device'"""
        query = query.strip().casefold()
        search = (f"WHERE instr(casefold(flow.name),?) OR instr(casefold(coalesce(grp.name,'')),?) OR EXISTS "
                  f"(SELECT 1 FROM ({devices}) WHERE instr(casefold(value),?)) OR EXISTS "
                  "(SELECT 1 FROM workflow_environments AS env WHERE env.workflow_id=flow.id AND "
                  "(instr(casefold(env.name),?) OR EXISTS (SELECT 1 FROM json_each(env.snapshot,'$.devices') AS device "
                  "JOIN json_each(env.snapshot,'$.run_settings.bindings') AS position "
                  "ON position.key=device.key WHERE instr(casefold(position.value),?))))") if query else ""
        terms = (query,) * 5 if query else ()
        if query and display_names:
            matches = [key for key, name in display_names.items() if query in name.casefold()]
            if matches:
                search += """ OR EXISTS (SELECT 1 FROM json_each(flow.generations)
                                             WHERE value IN (SELECT value FROM json_each(?)))
                              OR EXISTS (SELECT 1 FROM workflow_environments AS env,
                                      json_each(env.snapshot,'$.run_settings.expected_target_generations') AS gen
                                      WHERE env.workflow_id=flow.id AND gen.value IN (SELECT value FROM json_each(?)))"""
                terms += (json.dumps(matches),) * 2
        group_order = "grp.id IS NULL,grp.name_key,grp.id," if summary else ""
        with self._connection() as db:
            if query:
                db.create_function("casefold", 1, str.casefold, deterministic=True)
            db.execute("BEGIN")
            count = db.execute(
                f"SELECT count(*) FROM workflow_library AS flow {_GROUPS_JOIN} {search}", terms).fetchone()[0]
            fields = """flow.id,flow.name,flow.revision,json_extract(flow.definition,'$.description') AS description,
                        json_array_length(flow.definition,'$.steps') AS step_count,
                        grp.id AS group_id,grp.name AS group_name"""
            if summary:
                fields += f", (SELECT json_group_array(value) FROM ({devices})) AS devices"
                if display_names:
                    fields += ",flow.bindings,flow.generations"
                fields += """, json_array_length(flow.definition,'$.roles') AS position_count,
                    (SELECT default_id FROM workflow_environment_lists WHERE workflow_id=flow.id)
                    AS default_environment_id"""
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workflow_runs'").fetchone():
                    fields += """, (SELECT json_object('id',run.id,'state',run.state,'at',run.created_at,
                                        'repeatable',run.revision=flow.revision AND run.state='succeeded'
                                         AND json_extract(run.context,'$.reviewed_read') IS NOT NULL)
                                     FROM workflow_runs AS run WHERE run.workflow_id=flow.id
                                     ORDER BY run.created_at DESC,run.id LIMIT 1) AS latest_run"""
            rows = [dict(row) for row in db.execute(
                f"SELECT {fields} FROM workflow_library AS flow {_GROUPS_JOIN} {search} "
                f"ORDER BY {group_order}flow.updated DESC,flow.id LIMIT ? OFFSET ?",
                (*terms, limit, offset))]
            if summary and rows:
                # Fetch the current page in one query. Keep paths, commands, arguments and
                # device identity records out of the directory and console search results.
                by_id = {row["id"]: row for row in rows}
                for row in rows:
                    row["devices"] = json.loads(row["devices"])
                    if display_names:
                        self._directory_names(row, json.loads(row.pop("bindings")),
                                              json.loads(row.pop("generations")), display_names)
                    row["latest_run"] = json.loads(row.get("latest_run") or "null")
                    row["last_run_at"] = row["latest_run"].pop("at") if row["latest_run"] else None
                    if row["latest_run"] and row["latest_run"].pop("repeatable"):
                        row["repeatable"] = True
                    row["environments"] = []
                slots = ",".join("?" for _ in rows)
                for item in db.execute(f"""SELECT workflow_id,id,name,revision,
                        json_extract(snapshot,'$.run_settings.bindings') AS bindings,
                        json_extract(snapshot,'$.run_settings.expected_target_generations') AS generations,
                        json_extract(snapshot,'$.devices') AS devices FROM workflow_environments
                        WHERE workflow_id IN ({slots}) ORDER BY name_key""", tuple(by_id)):
                    row = by_id[item["workflow_id"]]
                    bindings = json.loads(item["bindings"])
                    environment = {
                        "id": item["id"], "name": item["name"], "stale": row["revision"] != item["revision"],
                        "devices": list(dict.fromkeys(bindings[k] for k in json.loads(item["devices"]) if k in bindings)),
                    }
                    if display_names:
                        self._directory_names(environment, bindings, json.loads(item["generations"] or "{}"), display_names)
                    row["environments"].append(environment)
            return {"workflows": rows, "total": count, "offset": offset}

    def get(self, id):
        with self._connection() as db:
            return self._view(self._read(db, id))

    @staticmethod
    def _group_revision(db):
        return db.execute("SELECT revision FROM workflow_group_revision WHERE singleton=1").fetchone()[0]

    @classmethod
    def _groups_snapshot(cls, db):
        groups = [dict(row) for row in db.execute("""
            SELECT grp.id,grp.name,count(member.workflow_id) AS count
            FROM workflow_groups AS grp LEFT JOIN workflow_group_members AS member ON member.group_id=grp.id
            GROUP BY grp.id ORDER BY grp.name_key,grp.id
        """)]
        return {"revision": cls._group_revision(db), "groups": groups}

    def groups(self):
        with self._connection() as db:
            db.execute("BEGIN")
            return self._groups_snapshot(db)

    def _mutate_groups(self, expected_revision, request_id, intent, update):
        if type(expected_revision) is not int or expected_revision < 0:
            raise RemoteError("invalid_params", "请提供分组列表中的版本号。")
        self._check_request_id(request_id)
        digest = self._intent_digest([*intent, expected_revision])
        with self._connection(write=True) as db:
            receipt = db.execute("SELECT intent,group_id FROM workflow_group_requests WHERE request_id=?",
                                 (request_id,)).fetchone()
            if receipt is not None:
                if receipt["intent"] != digest:
                    raise RemoteError("request_conflict", "同一请求编号已用于其他分组操作。")
                return {**self._groups_snapshot(db), "group_id": receipt["group_id"]}
            revision = self._group_revision(db)
            if revision != expected_revision:
                raise RemoteError("group_conflict", "工作流分组已更新，请刷新后重试。", {"revision": revision})
            changes_before = db.total_changes
            try:
                group_id = update(db)
            except sqlite3.IntegrityError as exc:
                if "workflow_groups.name_key" in str(exc):
                    raise RemoteError("group_name_exists", "已有同名工作流分组，请使用其他组名。") from None
                raise
            if db.total_changes != changes_before:
                db.execute("UPDATE workflow_group_revision SET revision=revision+1 WHERE singleton=1")
            db.execute("INSERT INTO workflow_group_requests VALUES (?,?,?)", (request_id, digest, group_id))
            return {**self._groups_snapshot(db), "group_id": group_id}

    @staticmethod
    def _require_group(db, group_id):
        if not isinstance(group_id, str) or re.fullmatch(r"[0-9a-f]{32}", group_id) is None:
            raise RemoteError("invalid_params", "请选择有效的工作流分组。")
        if db.execute("SELECT 1 FROM workflow_groups WHERE id=?", (group_id,)).fetchone() is None:
            raise RemoteError("group_not_found", "这个工作流分组已解散，请刷新分组列表。")

    @staticmethod
    def _move_to_group(db, workflow_id, group_id):
        if group_id is None:
            db.execute("DELETE FROM workflow_group_members WHERE workflow_id=?", (workflow_id,))
        else:
            db.execute("""
                INSERT INTO workflow_group_members(workflow_id,group_id) VALUES (?,?)
                ON CONFLICT(workflow_id) DO UPDATE SET group_id=excluded.group_id WHERE group_id!=excluded.group_id
            """, (workflow_id, group_id))

    def group_create(self, name, expected_revision, request_id, workflow_id=None):
        name = _group_name(name)

        def update(db):
            if workflow_id is not None:
                self._read(db, workflow_id)
            group_id = uuid.uuid4().hex
            db.execute("INSERT INTO workflow_groups VALUES (?,?,?)", (group_id, name, name.casefold()))
            if workflow_id is not None:
                self._move_to_group(db, workflow_id, group_id)
            return group_id

        return self._mutate_groups(expected_revision, request_id, ["create", name, workflow_id], update)

    def group_rename(self, group_id, name, expected_revision, request_id):
        name = _group_name(name)

        def update(db):
            self._require_group(db, group_id)
            db.execute("UPDATE workflow_groups SET name=?,name_key=? WHERE id=? AND name!=?",
                       (name, name.casefold(), group_id, name))
            return group_id

        return self._mutate_groups(expected_revision, request_id, ["rename", group_id, name], update)

    def group_move(self, workflow_id, group_id, expected_revision, request_id):
        def update(db):
            self._read(db, workflow_id)
            if group_id is not None:
                self._require_group(db, group_id)
            self._move_to_group(db, workflow_id, group_id)
            return group_id

        return self._mutate_groups(expected_revision, request_id, ["move", workflow_id, group_id], update)

    def group_dissolve(self, group_id, expected_revision, request_id):
        def update(db):
            self._require_group(db, group_id)
            db.execute("DELETE FROM workflow_group_members WHERE group_id=?", (group_id,))
            db.execute("DELETE FROM workflow_groups WHERE id=?", (group_id,))
            return group_id

        return self._mutate_groups(expected_revision, request_id, ["dissolve", group_id], update)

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
                   (id, definition["name"], _json(definition), _json(scripts), _next_updated(db)))
        return id

    @staticmethod
    def _checked_bindings(definition, bindings, generations):
        roles = {item["key"]: item for item in definition["roles"]}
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
        if not all(k in checked and roles[k]["kind"] == "device" and isinstance(v, (str, int))
                   for k, v in generations.items()):
            raise RemoteError("invalid_workflow_binding", "设备身份与选定位置不匹配。")
        return checked

    @staticmethod
    def _unique_draft(db, draft):
        # The write transaction holds the name index. The request lookup has
        # already run, so response loss cannot allocate a second title.
        base = draft["name"]
        if not db.execute("SELECT 1 FROM workflow_library WHERE name=?", (base,)).fetchone():
            return draft
        used = {row[0] for row in db.execute("SELECT name FROM workflow_library WHERE name GLOB ?", (base + " · *",))}
        index = 2
        while f"{base} · {index}" in used:
            index += 1
        return validate_definition({**draft, "name": f"{base} · {index}"})

    def save(self, definition, id=None, revision=None, request_id=None, *, initial_bindings=None, initial_generations=None):
        draft = validate_draft(definition) if id is None else validate_definition(definition)

        def update(db):
            if id is None:
                if revision is not None:
                    raise RemoteError("invalid_revision", "新建工作流时无需填写修订号。")
                saved = self._unique_draft(db, draft) if "name" not in definition else draft
                created = self._insert(db, saved, {})
                if initial_bindings:
                    pinned = initial_generations or {}
                    positions = self._checked_bindings(saved, initial_bindings, pinned)
                    db.execute("UPDATE workflow_library SET bindings=?,generations=? WHERE id=?",
                               (_json(positions), _json(pinned), created))
                return created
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
                        _next_updated(db), id))
            return id

        intent = ["save", id, revision, definition]
        if initial_bindings:
            intent.extend((initial_bindings, initial_generations))
        return self._mutate(request_id, intent, update)

    def bind(self, id, bindings, revision, *, target_generations=None, request_id=None):
        if not isinstance(bindings, dict) or not isinstance(target_generations or {}, dict):
            raise RemoteError("invalid_workflow_binding", "请按工作流声明的绑定位置提供设备或项目目录。")

        def update(db):
            row = self._read(db, id)
            self._revision(row, revision)
            generations = target_generations or {}
            checked = self._checked_bindings(json.loads(row["definition"]), bindings, generations)
            if checked != json.loads(row["bindings"]) or generations != json.loads(row["generations"]):
                db.execute("""UPDATE workflow_library SET bindings=?, generations=?, revision=revision+1,updated=?
                              WHERE id=?""", (_json(checked), _json(generations), _next_updated(db), id))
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

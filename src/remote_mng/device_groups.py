"""Local organization of device profiles, independent of connection configuration."""
import re
import sqlite3
import unicodedata
import uuid

from .errors import RemoteError


GROUP_FIELDS = {
    "device_group.list": set(),
    "device_group.create": {"name", "targets", "expected_revision"},
    "device_group.rename": {"group_id", "name", "expected_revision"},
    "device_group.move": {"group_id", "targets", "expected_revision"},
    "device_group.dissolve": {"group_id", "expected_revision"},
}


def _display_name(value):
    if isinstance(value, str):
        name = unicodedata.normalize("NFC", value.strip())
        if name == "未分组":
            raise RemoteError("invalid_group_name", "“未分组”用于显示尚未归组的连接，请使用其他组名。")
        if 1 <= len(name) <= 80 and all(ch.isprintable() for ch in name):
            return name
    raise RemoteError("invalid_group_name", "组名需要 1 到 80 个可显示字符。")


class DeviceGroups:
    def __init__(self, manager):
        self.config = manager.config
        self.lifecycle = manager.lifecycle
        self.db = manager.store.db
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS device_groups (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE);
            CREATE TABLE IF NOT EXISTS device_group_members (
                generation TEXT PRIMARY KEY, group_id TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS device_group_members_by_group ON device_group_members(group_id);
            CREATE TABLE IF NOT EXISTS device_group_revision (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), revision INTEGER NOT NULL);
            INSERT OR IGNORE INTO device_group_revision VALUES (1, 0);
            CREATE TABLE IF NOT EXISTS console_folded_groups (group_id TEXT PRIMARY KEY);
            CREATE TRIGGER IF NOT EXISTS console_forget_group AFTER DELETE ON device_groups
                BEGIN
                    DELETE FROM console_folded_groups WHERE group_id=OLD.id OR
                        (group_id='' AND NOT EXISTS (SELECT 1 FROM device_groups));
                END;
            CREATE TRIGGER IF NOT EXISTS device_group_retire_member
                AFTER UPDATE OF present ON target_generations
                WHEN OLD.present=1 AND NEW.present=0 AND EXISTS (
                    SELECT 1 FROM device_group_members WHERE generation=OLD.generation)
                BEGIN
                    DELETE FROM device_group_members WHERE generation=OLD.generation;
                    UPDATE device_group_revision SET revision=revision+1 WHERE singleton=1;
                END;
        """)

    def folded_groups(self):
        """Display only, independent of membership, exports and device bindings."""
        return [row[0] for row in self.db.execute("SELECT group_id FROM console_folded_groups ORDER BY group_id")]

    def set_folded(self, ids, folded):
        if (type(folded) is not bool or not isinstance(ids, list) or not 1 <= len(ids) <= 4096
                or any(not isinstance(key, str) or key and not re.fullmatch(r"[0-9a-f]{32}", key) for key in ids)):
            raise RemoteError("invalid_params", "Expected group IDs and a folded flag")
        # Ignore stale IDs. The empty string is the ungrouped section, only
        # present while at least one group exists. No revision or audit change.
        with self.db:
            if folded:
                self.db.executemany("""INSERT OR IGNORE INTO console_folded_groups
                    SELECT :id WHERE EXISTS(SELECT 1 FROM device_groups WHERE id=:id)
                    OR (:id='' AND EXISTS(SELECT 1 FROM device_groups))""",
                    ({"id": key} for key in set(ids)))
            else:
                self.db.executemany("DELETE FROM console_folded_groups WHERE group_id=?", ((key,) for key in set(ids)))

    def _revision(self):
        return self.db.execute("SELECT revision FROM device_group_revision WHERE singleton=1").fetchone()[0]

    def snapshot(self, generations):
        """Caller holds config.lock and passes the device identities in its snapshot."""
        groups = [{"id": group_id, "name": name} for group_id, name in self.db.execute(
            "SELECT id,name FROM device_groups ORDER BY name_key,id")]
        by_generation = dict(self.db.execute("SELECT generation,group_id FROM device_group_members"))
        members = {name: by_generation[generation] for name, generation in generations.items()
                   if generation in by_generation}
        return {"revision": self._revision(), "groups": groups, "members": members}

    def call(self, action, params):
        if set(params) - GROUP_FIELDS[action]:
            raise RemoteError("invalid_argument", "设备分组操作包含未知参数。")
        with self.config.lock:
            targets = self.config.read().get("targets", {})
            # Only device configuration operations may register a new identity.
            # A stale group selection cannot adopt an externally replaced endpoint.
            generations = self.lifecycle.generations_for(targets, reconcile=False)
            if action == "device_group.list":
                return self.snapshot(generations)
            expected = params.get("expected_revision")
            if type(expected) is not int or expected < 0:
                raise RemoteError("invalid_argument", "请提供分组列表中的版本号。")
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                current = self._revision()
                if current != expected:
                    raise RemoteError("group_conflict", "设备分组已更新，请刷新后重试。", {"revision": current})
                group_id = self._change(action, params, generations)
                return {**self.snapshot(generations), "group_id": group_id}

    def _change(self, action, params, generations):
        group_id = params.get("group_id")
        if action == "device_group.create":
            group_id = uuid.uuid4().hex
        elif action != "device_group.move" or "group_id" not in params or group_id is not None:
            if not isinstance(group_id, str) or not re.fullmatch(r"[0-9a-f]{32}", group_id):
                raise RemoteError("invalid_argument", "请选择有效的设备组。")
            if not self.db.execute("SELECT 1 FROM device_groups WHERE id=?", (group_id,)).fetchone():
                raise RemoteError("group_not_found", "该设备组已解散，请刷新分组列表。")

        selected = []
        if action in {"device_group.move", "device_group.create"}:
            requested = params.get("targets", [])
            if not isinstance(requested, list) or (not requested and action == "device_group.move"):
                raise RemoteError("invalid_argument", "请选择要移动的设备。")
            seen = set()
            for item in requested:
                if (not isinstance(item, dict) or set(item) != {"name", "generation"}
                        or not isinstance(item["name"], str) or not isinstance(item["generation"], str)
                        or not item["generation"] or item["name"] in seen):
                    raise RemoteError("invalid_argument", "每台设备需提供唯一名称和已核对的设备身份。")
                name, generation = item["name"], item["generation"]
                if generations.get(name) != generation:
                    raise RemoteError("target_binding_changed", "设备已删除、正在删除或连接身份已改变，请刷新后重试。",
                                      {"target": name})
                seen.add(name)
                selected.append((generation,))

        changed = self.db.total_changes
        if action in {"device_group.create", "device_group.rename"}:
            name = _display_name(params.get("name"))
            try:
                if action == "device_group.create":
                    self.db.execute("INSERT INTO device_groups VALUES (?,?,?)", (group_id, name, name.casefold()))
                else:
                    self.db.execute("UPDATE device_groups SET name=?,name_key=? WHERE id=? AND name!=?",
                                    (name, name.casefold(), group_id, name))
            except sqlite3.IntegrityError as exc:
                raise RemoteError("group_name_exists", "已有同名设备组，请使用其他组名。") from exc
        if action == "device_group.dissolve":
            self.db.execute("DELETE FROM device_group_members WHERE group_id=?", (group_id,))
            self.db.execute("DELETE FROM device_groups WHERE id=?", (group_id,))
        elif selected:
            if group_id is None:
                self.db.executemany("DELETE FROM device_group_members WHERE generation=?", selected)
            else:
                self.db.executemany("""INSERT INTO device_group_members VALUES (?,?)
                    ON CONFLICT(generation) DO UPDATE SET group_id=excluded.group_id
                    WHERE group_id!=excluded.group_id""", ((gen, group_id) for gen, in selected))
        if self.db.total_changes != changed:
            self.db.execute("UPDATE device_group_revision SET revision=revision+1 WHERE singleton=1")
        return group_id

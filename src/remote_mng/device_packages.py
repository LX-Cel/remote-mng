"""Reviewed device-only configuration exchange and its local recovery journal."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from collections import Counter

from .config import atomic_json
from .device_package_format import export_device, make_package, parse_package
from .errors import RemoteError
from .transports import _transfer_target


_FIELDS = {
    "export": {"names"},
    "preview": {"package", "renames", "skip"},
    "import": {"package", "renames", "skip", "plan_id", "request_id"},
}
_STATES = ("new", "duplicate", "conflict", "skipped")
_ROUTING_REQUIREMENTS = {"ssh_config", "login_flow", "transfer_endpoint"}


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _device_name(value):
    return isinstance(value, str) and re.fullmatch(r"[\w.-]{1,80}", value) is not None


def _effective_routes(config):
    routes = {"target": config, "jump": config.get("jump") or {}}
    try:
        transfer = _transfer_target(config)
    except RemoteError:
        transfer = {}
    return {**routes, "transfer": transfer, "transfer.jump": transfer.get("jump") or {}}


def _complete_requirement(requirement, config, routes):
    route = routes[requirement["route"]]
    kind = requirement["kind"]
    if kind == "transfer_endpoint":
        return bool((config.get("transfer") or {}).get("host"))
    if kind == "login_flow":
        return bool(route.get("login_flow") or route.get("login_steps"))
    if kind == "ssh_config":
        # An empty list is the portable file's disabling sentinel.
        return bool(route.get("ssh_config"))
    if kind == "private_key":
        return bool(route.get("client_keys") or route.get("password_ref") or route.get("password_env"))
    if kind == "host_key":
        return bool(route.get("known_hosts"))
    if kind == "proxy_auth":
        proxy = route.get("proxy") or {}
        return bool((proxy.get("username_ref") or proxy.get("username_env"))
                    and (proxy.get("password_ref") or proxy.get("password_env")))
    if kind == "password" and route.get("client_keys"):
        return True
    return bool(route.get(kind + "_ref") or route.get(kind + "_env"))


class DevicePackages:
    def __init__(self, manager, device_groups):
        self.config = manager.config
        self.lifecycle = manager.lifecycle
        self.groups = device_groups
        self.db = manager.store.db
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS device_import_receipts (
                request_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, plan_id TEXT NOT NULL,
                state TEXT NOT NULL, payload TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS device_import_receipts_state ON device_import_receipts(state);
            CREATE TABLE IF NOT EXISTS device_import_requirements (
                generation TEXT PRIMARY KEY, requirements TEXT NOT NULL);
        """)
        # Recover a published file without replaying an uncommitted import.
        # Divergent manual changes are preserved for explicit review.
        with self.config.lock:
            self._recover_pending(self.config.read())

    def call(self, action, params):
        if (not isinstance(action, str) or action not in _FIELDS or not isinstance(params, dict)
                or set(params) - _FIELDS[action]):
            raise RemoteError("invalid_argument", "设备包操作包含不支持的参数。")
        if action == "export":
            return self._export(params.get("names"))

        entries = parse_package(params.get("package"))
        names = {entry["name"] for entry in entries}
        renamed = params.get("renames", {})
        skipped = params.get("skip", [])
        if (not isinstance(renamed, dict) or set(renamed) - names or not all(map(_device_name, renamed.values()))
                or not isinstance(skipped, list) or not all(map(_device_name, skipped))
                or len(skipped) != len(set(skipped)) or set(skipped) - names
                or set(skipped) & renamed.keys()):
            raise RemoteError("invalid_argument", "请核对要改名或跳过的设备。")
        selection = {"entries": entries, "renames": renamed, "skip": sorted(skipped)}
        fingerprint = _digest(selection)
        with self.config.lock:
            document = self.config.read()
            if action == "preview":
                return self._plan(document, selection, fingerprint)[0]
            return self._apply(document, selection, fingerprint, params.get("plan_id"), params.get("request_id"))

    def _export(self, names):
        if (not isinstance(names, list) or not 1 <= len(names) <= 1000 or not all(map(_device_name, names))
                or len(names) != len(set(names))):
            raise RemoteError("invalid_argument", "请选择至少一台设备，设备名称不得重复。")
        with self.config.lock:
            targets = self.config.read().get("targets", {})
            if set(names) - targets.keys():
                raise RemoteError("target_not_found", "导出的设备已改变，请刷新列表后重新选择。")
            generations = self.lifecycle.generations_for(targets, reconcile=False)
            groups = self.groups.snapshot(generations)
            group_names = {group["id"]: group["name"] for group in groups["groups"]}
            items = []
            for name in names:
                item = export_device(name, targets[name], group_names.get(groups["members"].get(name)))
                for requirement in self.requirements_for(generations.get(name), targets[name]):
                    if requirement not in item["requirements"]:
                        item["requirements"].append(requirement)
                items.append(item)
            return {"package": make_package(items), "count": len(items), "remote_checked": False}

    def _plan(self, document, selection, fingerprint):
        targets = document.get("targets", {})
        groups = self.groups.snapshot({})
        current_groups = {group["name"].casefold(): group["name"] for group in groups["groups"]}
        renamed, skipped = selection["renames"], set(selection["skip"])
        names = Counter(renamed.get(entry["name"], entry["name"])
                        for entry in selection["entries"] if entry["name"] not in skipped)
        rows, staged = [], []
        counts = dict.fromkeys(_STATES, 0)
        target_revision = self.config._revision(document)
        group_revision = groups["revision"]
        for entry in selection["entries"]:
            name = entry["name"]
            imported_name = renamed.get(name, name)
            config = entry["config"]
            group = entry.get("group")
            attached = current_groups.get(group.casefold()) if group else None
            if name in skipped:
                state = "skipped"
            elif names[imported_name] > 1:
                state = "conflict"
            elif imported_name in targets:
                try:
                    current = export_device(imported_name, targets[imported_name])["config"]
                except RemoteError:
                    current = None
                state = "duplicate" if current == config else "conflict"
            else:
                state = "new"
            rows.append({"name": name, "import_name": imported_name, "group": attached or group,
                         "group_action": ("existing" if attached else "create") if group and state == "new" else None,
                         "state": state, "requirements": entry.get("requirements", []),
                         "endpoint": {key: config[key] for key in ("host", "port", "protocol", "username") if key in config}})
            counts[state] += 1
            if state == "new":
                staged.append({**entry, "name": imported_name, "group": attached or group})
        if len(targets) + len(staged) > 1000:
            raise RemoteError("invalid_device_package", "导入后的设备超过本机配置的数量上限。")
        if staged:
            devices = {**targets, **{entry["name"]: entry["config"] for entry in staged}}
            if len(json.dumps({**document, "targets": devices}, ensure_ascii=False, indent=2).encode("utf-8")) > 2 * 1024 * 1024:
                raise RemoteError("invalid_device_package", "导入后的本机配置超过 2 MiB，请减少本次导入的设备。")
        plan_id = _digest({"package": fingerprint, "devices": target_revision, "groups": group_revision})
        return {"plan_id": plan_id, "rows": rows, "counts": counts, "revision": target_revision,
                "group_revision": group_revision, "remote_checked": False}, staged

    def _receipt(self, request_id):
        return self.db.execute(
            "SELECT fingerprint,plan_id,state,payload FROM device_import_receipts WHERE request_id=?",
            (request_id,)).fetchone()

    def _apply(self, document, selection, fingerprint, plan_id, request_id):
        if not isinstance(plan_id, str) or not re.fullmatch(r"[a-f0-9]{64}", plan_id):
            raise RemoteError("invalid_argument", "请先预览并提交对应的导入计划。")
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", request_id):
            raise RemoteError("invalid_request_id", "导入请求编号必须为 1 到 128 个有效字符。")
        previous = self._receipt(request_id)
        if previous and (fingerprint, plan_id) != previous[:2]:
            raise RemoteError("request_conflict", "此请求编号已对应另一份设备导入计划。")
        if previous and previous[2] in {"succeeded", "needs_attention", "superseded"}:
            return json.loads(previous[3])
        if previous and previous[2] == "pending":
            result = self._recover_one(request_id, json.loads(previous[3]), document)
            if result is not None:
                return result
        plan, staged = self._plan(document, selection, fingerprint)
        if plan["plan_id"] != plan_id:
            raise RemoteError("device_import_plan_changed", "设备或分组已经变化，请重新预览。")
        self._recover_pending(document, skip_request=request_id)
        if self.groups.snapshot({})["revision"] != plan["group_revision"]:
            raise RemoteError("device_import_plan_changed", "设备或分组已经变化，请重新预览。")
        result = {**plan, "state": "succeeded", "request_id": request_id,
                  "imported": [entry["name"] for entry in staged]}
        if not staged:
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO device_import_receipts VALUES (?,?,?,'succeeded',?)",
                                (request_id, fingerprint, plan_id, _json(result)))
            return result

        after = {**document, "targets": {**document.get("targets", {})}}
        for entry in staged:
            name, config = entry["name"], entry["config"]
            self.lifecycle.guard_mutation(name, None, config)
            after["targets"][name] = config
        journal = {"entries": staged, "before_revision": plan["revision"],
                   "after_revision": self.config._revision(after), "result": result}
        backup_dir = self.config.home / "config-backups"
        backup_dir.mkdir(mode=0o700, exist_ok=True)
        backup = backup_dir / f"{plan['revision'][:16]}-{uuid.uuid4().hex[:8]}.json"
        atomic_json(backup, document)
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO device_import_receipts VALUES (?,?,?,'pending',?)",
                            (request_id, fingerprint, plan_id, _json(journal)))
        try:
            atomic_json(self.config.path, after)
            return self._finish(request_id, journal, after)
        except (OSError, sqlite3.Error) as exc:
            raise RemoteError("device_import_retry_required",
                              "设备导入结果需核对，请使用原请求编号重试。",
                              {"request_id": request_id}) from exc

    def _recover_pending(self, document, *, skip_request=None):
        for request_id, raw in self.db.execute(
                "SELECT request_id,payload FROM device_import_receipts WHERE state='pending'").fetchall():
            if request_id != skip_request:
                journal = json.loads(raw)
                recovered = self._recover_one(request_id, journal, document)
                if recovered is None and skip_request is not None:
                    # A fresh confirmation may replace a prior, provably
                    # unpublished write. Recovery never replays that old write.
                    self._complete_receipt(request_id, journal, "superseded")

    def _recover_one(self, request_id, journal, document):
        revision = self.config._revision(document)
        if revision == journal["before_revision"]:
            # Leave the same saved request available for a reviewed retry.
            return None
        targets = document.get("targets", {})
        if all(targets.get(entry["name"]) == entry["config"] for entry in journal["entries"]):
            return self._finish(request_id, journal, document)
        if not any(entry["name"] in targets for entry in journal["entries"]):
            # Nothing was published and an unrelated edit superseded the plan.
            return self._complete_receipt(request_id, journal, "superseded")
        # A subsequent local edit took precedence. Preserve those changes and
        # recover setup for only the entries that still match exactly.
        matching = [entry for entry in journal["entries"] if targets.get(entry["name"]) == entry["config"]]
        if matching:
            partial = {**journal, "entries": matching}
            return self._finish(request_id, partial, document, state="needs_attention")
        return self._complete_receipt(request_id, journal, "needs_attention")

    def _complete_receipt(self, request_id, journal, state):
        result = {**journal["result"], "state": state, "imported": []}
        with self.db:
            self.db.execute("UPDATE device_import_receipts SET state=?,payload=? WHERE request_id=?",
                            (state, _json(result), request_id))
        return result

    def _finish(self, request_id, journal, document, *, state="succeeded"):
        result = dict(journal["result"])
        memberships = {}
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            groups = self.groups.snapshot({})
            if groups["revision"] != result["group_revision"] or state == "needs_attention":
                # A new grouping decision takes precedence over a crash retry.
                result["grouping_needs_review"] = True
            generations = {}
            for entry in journal["entries"]:
                name = entry["name"]
                # Startup may already have reconciled this new device from the
                # exact same file. Reuse that incarnation during recovery.
                generation = self.lifecycle._register(name, entry["config"])
                generations[name] = generation
                if entry.get("requirements"):
                    self.db.execute("INSERT OR REPLACE INTO device_import_requirements VALUES (?,?)",
                                    (generation, _json(entry["requirements"])))
                if entry.get("group") and not result.get("grouping_needs_review"):
                    key = entry["group"].casefold()
                    memberships.setdefault(key, (entry["group"], []))[1].append(
                        {"name": name, "generation": generation})
            existing = {group["name"].casefold(): group["id"] for group in groups["groups"]}
            for key, (label, targets) in memberships.items():
                if key in existing:
                    self.groups._change("device_group.move", {"group_id": existing[key], "targets": targets}, generations)
                else:
                    self.groups._change("device_group.create", {"name": label, "targets": targets}, generations)
            result.update(state=state, imported=[entry["name"] for entry in journal["entries"]],
                          revision=self.config._revision(document),
                          group_revision=self.groups.snapshot({})["revision"])
            self.db.execute("UPDATE device_import_receipts SET state=?,payload=? WHERE request_id=?",
                            (state, _json(result), request_id))
        return result

    def inherit_requirements(self, previous_generation, new_generation):
        """Carry pending setup through a reviewed edit inside the lifecycle transaction."""
        self.db.execute("""INSERT OR IGNORE INTO device_import_requirements
            SELECT ?,requirements FROM device_import_requirements WHERE generation=?""",
                        (new_generation, previous_generation))

    def requirements_for(self, generation, config):
        if not generation:
            return []
        matches = self.db.execute("""SELECT target_generations.name, device_import_requirements.requirements
            FROM target_generations LEFT JOIN device_import_requirements USING(generation)
            WHERE generation=? AND present=1""", (generation,)).fetchone()
        if not matches:
            return []
        name, requirements = matches
        if requirements is not None:
            needed = json.loads(requirements)
        else:
            needed = []
            for (raw,) in self.db.execute("SELECT payload FROM device_import_receipts WHERE state='pending'"):
                for entry in json.loads(raw)["entries"]:
                    if entry["name"] == name:
                        needed = entry.get("requirements", [])
                        break
        if not needed:
            return []
        routes = _effective_routes(config)
        return [item for item in needed if not _complete_requirement(item, config, routes)]

    def guard_connection(self, generation, config, channel="both"):
        required = []
        for item in self.requirements_for(generation, config):
            is_transfer = item["route"].startswith("transfer")
            if (item["kind"] in _ROUTING_REQUIREMENTS and
                    (channel == "both" or channel == "terminal" and not is_transfer
                     or channel == "transfer" and (is_transfer or not config.get("transfer")))):
                required.append(item)
        if required:
            raise RemoteError("device_import_setup_required", "请先补齐导入设备的连接路线。",
                              {"requirements": required})

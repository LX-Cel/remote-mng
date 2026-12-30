"""Persistent, route-specific connection evidence and the shared device list view."""
from __future__ import annotations

import time

STATE_LABELS = {"never_connected": "待首次连接", "online": "可连接", "file_only": "仅文件可用",
                "unreachable": "连接不可达", "auth_required": "需要登录凭据", "trust_required": "需要核对身份",
                "stale": "确认已过期", "unknown": "状态待确认"}


class ConnectionEvidence:
    def __init__(self, manager):
        self.db = manager.store.db
        # A committed table is also the marker for the one-time legacy scan.
        with manager.config.lock:
            if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='monitor_connections'").fetchone():
                return
            bindings = {name: manager.target_check_binding(name) for name in manager.config.read().get("targets", {})}
            self._migrate(bindings)

    def _migrate(self, bindings):
        with self.db:
            self.db.execute("BEGIN")
            self.db.execute("""CREATE TABLE monitor_connections (
                generation TEXT, channel TEXT, fingerprint TEXT NOT NULL, confirmed REAL NOT NULL,
                PRIMARY KEY (generation,channel))""")
            # Quick checks in old versions returned only a transient receipt. Session
            # records are created after login; their creation time survives later closes.
            for name, generation, fingerprint, confirmed in self.db.execute("""
                SELECT json_extract(data,'$.target'),json_extract(data,'$.target_generation'),
                       json_extract(data,'$.target_config_fingerprint'),MAX(CASE kind
                           WHEN 'session' THEN json_extract(data,'$.created_at')
                           WHEN 'inspection_run' THEN json_extract(data,'$.result.checked_at')
                           ELSE json_extract(data,'$.checked_at') END)
                FROM records WHERE kind='session' OR (kind='target_inspection' AND json_extract(data,'$.connection.connected')=1)
                    OR (kind='inspection_run' AND json_extract(data,'$.result.connection.connected')=1)
                GROUP BY 1,2,3
                UNION ALL
                SELECT target,generation,json_extract(data,'$.last_good.binding.target_config_fingerprint'),
                       json_extract(data,'$.last_good.observed_at')
                FROM device_monitor WHERE json_extract(data,'$.last_good.state')='online'
                    AND json_extract(data,'$.last_good.binding.target_generation')=generation
                ORDER BY 4
            """):
                binding = bindings.get(name)
                if (binding and binding["target_generation"] == generation
                        and binding["target_config_fingerprint"] == fingerprint and isinstance(confirmed, (int, float))):
                    self.record(binding, "terminal", confirmed)

    def record(self, binding, channel, observed_at, *, db=None):
        # Replacing the row assigns a new SQLite rowid even when the wall clock
        # returns the same time. A pending probe can distinguish a later login.
        db = self.db if db is None else db
        db.execute("INSERT OR REPLACE INTO monitor_connections VALUES (?,?,?,?)",
                   (binding["target_generation"], channel, binding["target_config_fingerprint"], observed_at))

    def routes(self, generation):
        return {channel: (fingerprint, confirmed, revision) for channel, fingerprint, confirmed, revision in self.db.execute(
            "SELECT channel,fingerprint,confirmed,rowid FROM monitor_connections WHERE generation=?", (generation,))}

    def all_routes(self):
        routes = {}
        for gen, channel, fingerprint, confirmed, revision in self.db.execute("""
                SELECT c.generation,c.channel,c.fingerprint,c.confirmed,c.rowid FROM monitor_connections c
                JOIN target_generations g ON g.generation=c.generation WHERE g.present=1"""):
            routes.setdefault(gen, {})[channel] = (fingerprint, confirmed, revision)
        return routes

    def monitored_targets(self):
        return self.db.execute("""SELECT g.name,g.generation FROM target_generations g
            WHERE g.present=1 AND (EXISTS (SELECT 1 FROM monitor_connections c WHERE c.generation=g.generation)
                OR EXISTS (SELECT 1 FROM device_monitor m WHERE m.generation=g.generation
                           AND json_extract(m.data,'$.settings.enabled')=1))""").fetchall()


def preferred_channel(binding, routes):
    current = {channel for channel, route in routes.items() if route[0] == binding["target_config_fingerprint"]}
    # Retain subscription across a credential edit, but prefer a newly verified
    # file endpoint over an older terminal configuration until that terminal is used.
    for known in (current, routes):
        for channel in ("terminal", "file"):
            if channel in known:
                return channel
    return None


def channel_status(channel, binding, record, routes, now):
    fingerprint, confirmed, revision = routes.get(channel, (None, None, None))
    if fingerprint != binding["target_config_fingerprint"]:
        confirmed = None
    snapshot = record.get("route_observations", {}).get(channel, record["snapshot"])
    if snapshot.get("binding") != binding or snapshot.get("channel", "terminal") != channel:
        snapshot = {}
    max_age = max(30, 2 * record["settings"]["interval"])
    state = "unknown" if channel in routes else "never_connected"
    if confirmed is not None:
        state = "online" if now - confirmed <= max_age else "stale"
    error = None
    if snapshot.get("error"):
        current_error = (snapshot["connection_revision"] == revision if "connection_revision" in snapshot
                         else snapshot.get("started_at", snapshot["observed_at"]) >= (confirmed or 0))
        if current_error:
            state = snapshot["state"] if snapshot["state"] in ("unreachable", "auth_required", "trust_required") else "unknown"
            error = snapshot["error"]
    return {"state": state, "last_confirmed_at": confirmed, "observed_at": snapshot.get("observed_at"), "error": error}


def summary(binding, record, routes, local_sessions):
    now = time.time()
    channels = {key: channel_status(key, binding, record, routes, now) for key in ("terminal", "file")}
    available = next((key for key in channels if channels[key]["state"] == "online"), None)
    channel = available or preferred_channel(binding, routes)
    snapshot = record["snapshot"]
    if not channel and snapshot.get("binding") == binding and snapshot.get("error"):
        channel = snapshot.get("channel", "terminal")
    selected = channels[channel or "terminal"]
    state = "file_only" if available == "file" else selected["state"]
    confirmed = selected["last_confirmed_at"]
    max_age = max(30, 2 * record["settings"]["interval"])
    good = record.get("last_good", {})
    terminal = record.get("route_observations", {}).get("terminal", snapshot if snapshot.get("channel", "terminal") == "terminal" else {})
    usable = (state == "online" and good.get("binding") == binding and not terminal.get("metrics_unavailable")
              and now - good.get("observed_at", 0) <= max_age)
    sessions = good.get("sessions", {}).get("count") if usable else None
    alerts = []
    if usable:
        for metric in ("cpu", "memory"):
            percent = good.get("metrics", {}).get(metric + "_percent")
            if percent is not None and percent >= 90:
                alerts.append({"metric": metric, "percent": percent})
    attention = any(route["state"] in ("unreachable", "auth_required", "trust_required", "stale", "unknown")
                    for route in channels.values())
    label = STATE_LABELS[state]
    if all(channels[key]["state"] != "never_connected" for key in channels):
        label = " · ".join(name + ("可用" if channels[key]["state"] == "online" else STATE_LABELS[channels[key]["state"]])
                           for key, name in (("terminal", "终端"), ("file", "传包")))
    primary = ("file" if state == "file_only" else "repair" if state in ("auth_required", "trust_required")
               else "terminal" if state == "online" or routes and state in ("stale", "unknown") else "test")
    recovery = {}
    for key, report in channels.items():
        action = {"trust_required": "verify_identity", "auth_required": "provide_credentials"}.get(report["state"])
        if not action:
            continue
        error = report["error"] or {}
        recovery = {"channel": key, "action": action}
        if error.get("route") in {"target", "jump", "transfer", "transfer.jump"}:
            recovery["route"] = error["route"]
        break
    return {"state": state, "enrolled": bool(routes), "channel": channel, "channels": channels,
            **({"recovery": recovery} if recovery else {}),
            "state_label": label, "primary_action": primary,
            "collection_deferred": record.get("deferred") if record.get("deferred", {}).get("binding") == binding else None,
            "last_confirmed_at": confirmed,
            "local_sessions": local_sessions, "system_logins": sessions, "alerts": alerts,
            "needs_attention": attention or bool(alerts)}

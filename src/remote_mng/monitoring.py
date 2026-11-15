"""Monitor proven device routes and keep bounded, identity-bound observations.

No remote installation, command hooks, audit-policy changes or attribution to people.
Reads always use an independent command connection; overview queries are local-only.
"""
from __future__ import annotations

import asyncio
import base64
from contextlib import contextmanager
import hashlib
import json
import math
import re
import secrets
import shlex
import time
from importlib.resources import files
from pathlib import PurePosixPath

from .errors import RemoteError
from .monitor_evidence import ConnectionEvidence, preferred_channel, summary
from .target_environment import declared_profile
from .redact import Redactor, target_secrets
from . import transports

DEFAULTS = {"enabled": False, "interval": 15, "watch_paths": [], "log_paths": []}
MAX_EVENTS = 1000


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def validate_settings(settings):
    if not isinstance(settings, dict) or set(settings) - set(DEFAULTS):
        raise RemoteError("invalid_monitor_settings", "监测设置包含不支持的字段。")
    result = {**DEFAULTS, **settings}
    if type(result["enabled"]) is not bool or type(result["interval"]) is not int or not 5 <= result["interval"] <= 300:
        raise RemoteError("invalid_monitor_settings", "刷新间隔必须为 5–300 秒，启用状态必须为布尔值。")
    for key in ("watch_paths", "log_paths"):
        values = result[key]
        if not isinstance(values, list) or len(values) > 8:
            raise RemoteError("invalid_monitor_settings", "每类最多监测 8 个普通文件。")
        normalized = []
        for value in values:
            if (not isinstance(value, str) or not value.startswith("/") or len(value) > 512
                    or any(ord(c) < 32 or ord(c) == 127 for c in value)
                    or ".." in PurePosixPath(value).parts or value.startswith(("/proc/", "/sys/", "/dev/"))):
                raise RemoteError("invalid_monitor_settings", "请输入绝对文件路径；不支持设备文件、父目录跳转或控制字符。")
            if value not in normalized:
                normalized.append(value)
        result[key] = normalized
    return result


def build_probe(settings, cursors, nonce):
    script = files("remote_mng").joinpath("assets/monitor-v1.sh").read_text(encoding="utf-8")
    script = "RMG_MON_NONCE=" + shlex.quote(nonce) + "\n" + script
    for index, path in enumerate(settings["watch_paths"]):
        script += f"\nrmg_file {index} {shlex.quote(path)}\n"
    for index, path in enumerate(settings["log_paths"]):
        cursor = cursors.get(path, {})
        identity = str(cursor.get("identity", ""))
        offset = max(0, int(cursor.get("offset", 0)))
        script += f"\nrmg_log {index} {shlex.quote(path)} {shlex.quote(identity)} {offset}\n"
    return script + '\nrmg_emit done "$RMG_MON_NONCE"\n'


def parse_probe(output, nonce):
    if not isinstance(output, str) or len(output) > 256 * 1024:
        raise RemoteError("monitor_protocol_error", "设备返回的监测数据超过限制。")
    result = {}
    for line in output.splitlines():
        if not line.startswith("RMG_MON_1\t"):
            continue
        pieces = line.split("\t")
        if len(pieces) != 3 or pieces[1] in result or not re.fullmatch(r"[a-z_0-9]+", pieces[1]):
            raise RemoteError("monitor_protocol_error", "设备返回的监测数据不完整。")
        try:
            result[pieces[1]] = base64.b64decode(pieces[2], validate=True).decode("utf-8", errors="replace")
        except ValueError:
            raise RemoteError("monitor_protocol_error", "设备返回的监测编码无效。") from None
    if result.get("nonce") != nonce or result.get("done") != nonce:
        raise RemoteError("monitor_protocol_error", "未收到完整采集结果；不能据此判断设备状态。")
    return result


def parse_sessions(raw):
    source = raw.get("sessions_source", "unavailable")
    rows = []
    ignored = 0
    if source == "who":
        collector = raw.get("collector_tty", "").removeprefix("/dev/").strip()
        for line in raw.get("sessions", "").splitlines()[:128]:
            match = re.match(r"^(\S+)\s+(\S+)\s+(.+?)(?:\s+\(([^()]*)\))?$", line)
            if not match:
                ignored += 1
                continue
            user, tty, login_time, origin = match.groups()
            rows.append({"username": user[:128], "terminal": tty[:128], "source": (origin or "")[:256],
                         "login_time": login_time[:128], "monitor_connection": bool(collector and tty == collector),
                         "identity": hashlib.sha256(f"{user}\0{tty}\0{login_time}\0{origin}".encode()).hexdigest()[:24]})
    return {"source": source, "coverage": "partial" if source == "who" else "unavailable",
            "count": len(rows) if source == "who" else None, "rows": rows, "unparsed_lines": ignored,
            "advice": "系统登录记录可能遗漏无终端连接；会话数不等于人数，0 条记录不证明无人使用。"}


def _number(text):
    try:
        value = float(text)
        return value if math.isfinite(value) and value >= 0 else None
    except (ValueError, TypeError):
        return None


def metrics(raw, previous):
    memory = {m.group(1): int(m.group(2)) * 1024 for m in re.finditer(r"^(\w+):\s+(\d+) kB$", raw.get("memory", ""), re.M)}
    total, available = memory.get("MemTotal"), memory.get("MemAvailable")
    cpu = None
    counters = None
    match = re.search(r"^cpu\s+([\d ]+)$", raw.get("cpu", ""), re.M)
    if match:
        values = [int(n) for n in match[1].split()]
        if len(values) >= 4:
            counters = [sum(values[:8]), values[3] + (values[4] if len(values) > 4 else 0)]
            before = previous.get("cpu_counters") if raw.get("boot_id") and previous.get("boot_id") == raw["boot_id"] else None
            if before and counters[0] > before[0] and counters[1] >= before[1]:
                cpu = round(max(0, min(100, 100 * (1 - (counters[1] - before[1]) / (counters[0] - before[0])))), 1)
    free = None
    for line in raw.get("disk", "").splitlines():
        parts = line.split()
        for index, word in enumerate(parts):
            if re.fullmatch(r"\d+%", word) and index >= 1 and parts[index - 1].isdigit():
                free = int(parts[index - 1]) * 1024
    return {"hostname": raw.get("hostname", "")[:256], "boot_id": raw.get("boot_id", "")[:128],
            "uptime_seconds": _number(raw.get("uptime", "").split(" ")[0]),
            "load_1m": _number(raw.get("load", "").split(" ")[0]), "cpu_percent": cpu, "cpu_counters": counters,
            "memory_total_bytes": total, "memory_available_bytes": available,
            "memory_percent": round(100 * (total - available) / total, 1) if total and available is not None and available <= total else None,
            "root_free_bytes": free, "remote_time": _number(raw.get("remote_time"))}


def safe_text(value, redactor):
    value = redactor.clean(str(value))
    value = re.sub(r"(?i)(password|passwd|token|secret|api[_-]?key)(\s*[=:]\s*)[^\s,;]+", r"\1\2[REDACTED]", value)
    value = re.sub(r"(?i)Bearer\s+\S+", "Bearer [REDACTED]", value)
    return "".join(c for c in value if ord(c) >= 32 or c == "\t")[:2000]


class DeviceMonitoring:
    def __init__(self, manager):
        self.manager = manager
        self.db = manager.store.db
        self.db.execute("CREATE TABLE IF NOT EXISTS device_monitor (generation TEXT PRIMARY KEY, target TEXT, data TEXT)")
        self.db.execute("CREATE TABLE IF NOT EXISTS device_events (id INTEGER PRIMARY KEY AUTOINCREMENT, generation TEXT, observed REAL, data TEXT)")
        self.db.execute("CREATE INDEX IF NOT EXISTS device_events_generation ON device_events(generation,id)")
        self.db.commit()
        self.evidence = ConnectionEvidence(manager)
        self.scheduler = None
        self.tasks = {}
        self.semaphore = asyncio.Semaphore(2)
        self.next_due = {}
        self.fragments = {}  # Incomplete log lines never persist to disk before redaction.
        self.event_batch = 0

    def _binding(self, target):
        return self.manager.target_check_binding(target)

    def _load(self, target):
        binding = self._binding(target)
        row = self.db.execute("SELECT data FROM device_monitor WHERE generation=?", (binding["target_generation"],)).fetchone()
        record = json.loads(row[0]) if row else {"settings": validate_settings({}), "revision": 0, "snapshot": {}, "cursors": {}}
        return binding, record

    def _save(self, target, binding, record):
        self.db.execute("INSERT OR REPLACE INTO device_monitor VALUES (?,?,?)", (binding["target_generation"], target, _json(record)))
        self.db.commit()

    def connected(self, target, binding, channel="terminal"):
        """Called only with a successful user operation's captured route binding."""
        if channel not in ("terminal", "file"):
            raise ValueError("Unknown monitored connection route")
        with self.manager.config.lock:
            try:
                current = self._binding(target)
            except RemoteError:
                return
            if binding != current:
                return
            generation = binding["target_generation"]
            with self.db:
                self.evidence.record(binding, channel, time.time())
                self.db.execute("""UPDATE device_monitor SET data=json_set(data,'$.failures',0) WHERE generation=?
                    AND json_extract(data,'$.failures')>0 AND coalesce(json_extract(data,'$.snapshot.channel'),'terminal')=?""",
                                (generation, channel))
            # One registration per device. Active usage must not starve resource samples.
            next_sample = time.monotonic() + DEFAULTS["interval"]
            self.next_due[generation] = min(self.next_due.get(generation, next_sample), next_sample)

    def _event(self, generation, kind, title, **details):
        now = time.time()
        value = {"kind": kind, "title": title, "observed_at": now, "evidence": "observation", **details}
        self.db.execute("INSERT INTO device_events(generation,observed,data) VALUES (?,?,?)", (generation, now, _json(value)))
        if not self.event_batch:
            self._prune_events(generation)

    def _prune_events(self, generation):
        self.db.execute("DELETE FROM device_events WHERE generation=? AND id NOT IN (SELECT id FROM device_events WHERE generation=? ORDER BY id DESC LIMIT ?)", (generation, generation, MAX_EVENTS))
        self.db.execute("DELETE FROM device_events WHERE observed<? OR id NOT IN (SELECT id FROM device_events ORDER BY id DESC LIMIT 10000)", (time.time() - 7 * 86400,))
        self.db.commit()

    @contextmanager
    def _events_batch(self, generation):
        # No await inside this scope. Bounded log bursts commit/prune once, not per line.
        self.event_batch += 1
        try:
            yield
        finally:
            self.event_batch -= 1
            if not self.event_batch:
                self._prune_events(generation)

    def local_session_counts(self):
        counts = {}
        for session in self.manager.sessions.values():
            row = self.manager.store.get(session.id)
            if row.get("state") == "open":
                key = (row.get("target"), row.get("target_generation"))
                counts[key] = counts.get(key, 0) + 1
        return counts

    def status(self, target, *, session_counts=None):
        binding, record = self._load(target)
        snapshot = record["snapshot"]
        matching = snapshot.get("binding") == binding
        if not matching:
            snapshot = {}
        age = time.time() - snapshot.get("observed_at", 0)
        stale = not matching or age > max(30, 2 * record["settings"]["interval"]) or snapshot.get("state") != "online"
        counts = self.local_session_counts() if session_counts is None else session_counts
        local = counts.get((target, binding["target_generation"]), 0)
        routes = self.evidence.routes(binding["target_generation"])
        return {"target": target, **binding, "settings": record["settings"], "revision": record["revision"],
                "snapshot": snapshot, "stale": stale, "local_sessions": local,
                "summary": summary(binding, record, routes, local),
                "collecting": binding["target_generation"] in self.tasks,
                "retention": {"days": 7, "per_device_events": MAX_EVENTS, "total_events": 10000}}

    def configure(self, target, settings, expected_revision=None, expected_generation=None, expected_config_fingerprint=None):
        with self.manager.config.lock:
            if expected_config_fingerprint is not None:
                self.manager.target_check_binding(target, expected_generation, expected_config_fingerprint)
            return self._configure(target, settings, expected_revision, expected_generation)

    def _configure(self, target, settings, expected_revision, expected_generation):
        binding, record = self._load(target)
        if expected_generation is not None and expected_generation != binding["target_generation"]:
            raise RemoteError("monitor_conflict", "设备已变化，请刷新后重试。")
        if expected_revision is not None and (type(expected_revision) is not int or expected_revision != record["revision"]):
            raise RemoteError("monitor_conflict", "监测设置已变化，请刷新后重试。")
        selected = validate_settings({**record["settings"], **settings}) if isinstance(settings, dict) else validate_settings(settings)
        if "enabled" not in settings and any(settings.get(k) for k in ("watch_paths", "log_paths")):
            selected["enabled"] = True
        record.update(settings=selected, revision=record["revision"] + 1)
        record["cursors"] = {p: c for p, c in record["cursors"].items() if p in selected["log_paths"]}
        for key in list(self.fragments):
            if key[0] == binding["target_generation"] and key[1] not in selected["log_paths"]:
                del self.fragments[key]
        self._save(target, binding, record)
        self._event(binding["target_generation"], "monitor", "监测设置已更新")
        self.next_due[binding["target_generation"]] = 0
        return self.status(target)

    def events(self, target, before=None, limit=100):
        binding, _ = self._load(target)
        if type(limit) is not int or not 1 <= limit <= 500 or (before is not None and (type(before) is not int or not 1 <= before <= 9223372036854775807)):
            raise RemoteError("invalid_range", "时间线每页应为 1–500 条。")
        self.db.execute("DELETE FROM device_events WHERE observed<?", (time.time() - 7 * 86400,))
        self.db.commit()
        rows = self.db.execute("SELECT id,data FROM device_events WHERE generation=? AND id<? ORDER BY id DESC LIMIT ?",
                               (binding["target_generation"], before or 9223372036854775807, limit)).fetchall()
        return {"target": target, **binding, "events": [{"id": i, **json.loads(data)} for i, data in rows],
                "next_before": rows[-1][0] if len(rows) == limit else None,
                "advice": "按本机采集时间排列；相邻事件不构成因果或人员归责证据。"}

    def start(self):
        if self.scheduler is None:
            self.scheduler = asyncio.create_task(self._loop())

    def _begin(self, target, binding, *, scheduled=False):
        generation = binding["target_generation"]
        if generation not in self.tasks:
            task = asyncio.create_task(self._refresh(target, binding, scheduled))
            self.tasks[generation] = task

            def finished(done):
                if self.tasks.get(generation) is done:
                    self.tasks.pop(generation)
                if not done.cancelled():
                    done.exception()  # Errors during deletion have no current device to update.

            task.add_done_callback(finished)
        return self.tasks[generation]

    def request_cancel(self, generation):
        task = self.tasks.get(generation)
        if task:
            task.cancel()
        self.next_due.pop(generation, None)
        for key in list(self.fragments):
            if key[0] == generation:
                self.fragments.pop(key)
        return task

    def inherit_routes(self, previous_generation, new_generation):
        """A local Helper directory edit preserves monitoring intent, never sample evidence."""
        with self.db:
            self.db.execute("""INSERT INTO monitor_connections (generation,channel,fingerprint,confirmed)
                SELECT ?,channel,'',confirmed FROM monitor_connections WHERE generation=?""",
                            (new_generation, previous_generation))
            previous = self.db.execute("SELECT target,data FROM device_monitor WHERE generation=?", (previous_generation,)).fetchone()
            if previous:
                settings = json.loads(previous[1])["settings"]
                self.db.execute("INSERT INTO device_monitor VALUES (?,?,?)",
                                (new_generation, previous[0], _json({"settings": settings, "revision": 0, "snapshot": {}, "cursors": {}})))

    async def cancel(self, generation):
        task = self.request_cancel(generation)
        if task:
            await asyncio.gather(task, return_exceptions=True)

    async def _loop(self):
        while True:
            if not self.manager.maintenance and not self.manager.closing:
                for target, generation in self.evidence.monitored_targets():
                    if generation in self.tasks or time.monotonic() < self.next_due.get(generation, 0):
                        continue
                    try:
                        binding, record = self._load(target)
                    except RemoteError:
                        continue
                    if binding["target_generation"] != generation:
                        continue
                    routes = self.evidence.routes(generation)
                    status = summary(binding, record, routes, 0)
                    if status["state"] not in ("auth_required", "trust_required"):
                        self._begin(target, binding, scheduled=True)
                    else:
                        self.next_due[generation] = time.monotonic() + min(15, record["settings"]["interval"])
            await asyncio.sleep(1)

    async def refresh(self, target, expected_generation=None, expected_config_fingerprint=None):
        binding = self.manager.target_check_binding(target, expected_generation, expected_config_fingerprint)
        task = self._begin(target, binding)
        try:
            result = await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.cancelled() and not asyncio.current_task().cancelling():
                raise RemoteError("target_binding_changed", "设备监测已停止，请重新核对设备。") from None
            raise
        if any(result.get(key) != value for key, value in binding.items()):
            raise RemoteError("target_binding_changed", "设备配置已变更，请重新核对设备。")
        return result

    async def _presence(self, cfg, channel):
        if channel == "file":
            async with transports.ssh_connection(transports._transfer_target(cfg), file_channel=True):
                return
        if cfg.get("protocol") == "ssh" and not (cfg.get("login_steps") or cfg.get("login_flow")):
            async with transports.ssh_connection(cfg):
                return
        terminal = await transports.open_terminal(cfg)
        await terminal.close()

    async def _refresh(self, target, binding, scheduled):
        generation = binding["target_generation"]
        async with self.semaphore:
            with self.manager.config.lock:
                latest_binding, record = self._load(target)
                if binding != latest_binding:
                    raise RemoteError("target_binding_changed", "设备配置已变更，请重新核对设备。")
                cfg = self.manager.config.target(target)
            routes = self.evidence.routes(generation)
            channel = preferred_channel(binding, routes) or "terminal"
            good = record.get("last_good", record["snapshot"])
            old = good if good.get("binding") == binding else {}
            snapshot = {"binding": binding, "started_at": time.time(), "state": "unknown", "channel": channel}
            login_observed_at = None

            def observed(route):
                nonlocal login_observed_at
                if route == channel:
                    login_observed_at = time.time()

            try:
                if self.manager.maintenance:
                    raise RemoteError("update_in_progress", "本地管理器正在更新，监测暂缓。")
                self.manager.testing.guard_target(target, "monitor.refresh")
                cfg = {**cfg, "connect_timeout": min(5, cfg.get("connect_timeout", 15))}
                redactor = Redactor(target_secrets(cfg))
                allowed = cfg.get("allowed_actions")
                previous = record["snapshot"]
                limited = (scheduled and previous.get("binding") == binding and previous.get("channel") == channel
                           and previous.get("retry_metrics_at", 0) > time.time() and (allowed is None or "check" in allowed))
                collect = (channel == "terminal" and not limited and cfg["shell"] in ("posix", "auto")
                           and (allowed is None or "exec" in allowed) and declared_profile(self.manager, binding) != "ibmc-cli")
                action = "exec" if collect else "transfer" if channel == "file" else "check"
                if allowed is not None and action not in allowed:
                    raise RemoteError("action_denied", "此设备配置未授权该监测操作。")
                settings = record["settings"] if record["settings"]["enabled"] else DEFAULTS
                raw = None
                async with asyncio.timeout(12):
                    if collect:
                        nonce = secrets.token_hex(16)
                        probe_cfg = transports.ConnectionTarget(cfg, observed)
                        response = await transports.run_command(probe_cfg, build_probe(settings, record["cursors"], nonce), timeout=8)
                        login_observed_at = time.time()
                        if response.get("exit_code") != 0:
                            raise RemoteError("monitor_unsupported", "当前入口无法采集系统指标。")
                        raw = parse_probe(response["stdout"], nonce)
                        snapshot.update(self._system_sample(raw, settings, old))
                    else:
                        await self._presence(cfg, channel)
                        snapshot["metrics_unavailable"] = "文件入口不提供系统指标。" if channel == "file" else "当前终端入口不提供系统指标。"
                        if limited:
                            snapshot["retry_metrics_at"] = previous["retry_metrics_at"]
                snapshot["state"] = "online"
                snapshot = redactor.structured(snapshot)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                error = exc if isinstance(exc, RemoteError) else RemoteError("timeout" if isinstance(exc, TimeoutError) else "monitor_failed", "状态采集未完成，请稍后重试。")
                code = error.code
                message = safe_text(error.message, Redactor(target_secrets(cfg)))
                failure = self._failure_state(code)
                if login_observed_at is not None and (failure == "unverified" or code == "timeout"):
                    # The transport confirmed this login before its capability probe failed.
                    snapshot.update(state="online", metrics_unavailable=message, retry_metrics_at=time.time() + 300)
                else:
                    snapshot.update(state=failure, error={"code": code, "message": message})
                raw = None
            with self.manager.config.lock:
                latest_binding, latest = self._load(target)
                if latest_binding != binding:
                    raise RemoteError("target_binding_changed", "设备配置已变更，请重新核对设备。")
                if latest["revision"] != record["revision"]:
                    return self.status(target)
                if snapshot.get("error"):
                    route = routes.get(channel)
                    if route != self.evidence.routes(generation).get(channel):
                        # A user connected while our older attempt was in flight.
                        # Preserve that confirmation, its retry deadline and timeline.
                        return self.status(target)
                    snapshot["connection_revision"] = route[2] if route else None
                snapshot["observed_at"] = time.time()
                if snapshot["state"] == "online":
                    if raw is not None:
                        with self._events_batch(generation):
                            self._changes(generation, old, snapshot)
                            if settings["log_paths"]:
                                self._logs(generation, raw, record, redactor)
                        record["last_good"] = snapshot
                    if record["snapshot"].get("state") not in ("online", None):
                        self._event(generation, "connection", "设备入口恢复连接")
                    self.evidence.record(binding, channel, login_observed_at or snapshot["observed_at"])
                    record["failures"] = 0
                else:
                    if record["snapshot"].get("state") != snapshot["state"] or record["snapshot"].get("error") != snapshot.get("error"):
                        self._event(generation, "connection", snapshot["error"]["message"], error_code=snapshot["error"]["code"])
                    record["failures"] = min(6, record.get("failures", 0) + 1)
                record["snapshot"] = snapshot
                self._save(target, binding, record)
            self.next_due[generation] = time.monotonic() + min(300, record["settings"]["interval"] * 2 ** record.get("failures", 0))
            return self.status(target)

    @staticmethod
    def _failure_state(code):
        if "host_key" in code:
            return "trust_required"
        if code in ("login_required", "login_failed", "vault_locked") or any(w in code for w in ("auth", "credential", "password")):
            return "auth_required"
        if code in {"connection_failed", "connection_timeout", "connection_refused", "connection_lost", "timeout", "network_error", "dns_failed"}:
            return "unreachable"
        return "unverified"

    @staticmethod
    def _system_sample(raw, settings, old):
        watch = []
        for index, path in enumerate(settings["watch_paths"]):
            value = raw.get(f"file_{index}", "")
            match = re.fullmatch(r"([a-f0-9]{64}|\d+)\s+(\d+)\s*", value)
            valid = bool(match and int(match[2]) <= 16777216)
            watch.append({"path": path, "state": "available" if valid else "unavailable",
                          "fingerprint": f"{'sha256' if len(match[1]) == 64 else 'cksum'}:{match[1]}:{match[2]}" if valid else None,
                          "advice": "普通文件只读校验，最大 16 MiB；校验值用于发现变化，不提供防篡改证明。"})
        return {"metrics": metrics(raw, old.get("metrics", {})), "sessions": parse_sessions(raw), "files": watch,
                "log_sources": [{"path": path, "state": raw.get(f"log_status_{i}", "unsupported")} for i, path in enumerate(settings["log_paths"])]}

    def _changes(self, generation, old, new):
        if old.get("state") != "online":
            self._event(generation, "connection", "设备状态采集成功")
        previous_boot = old.get("metrics", {}).get("boot_id")
        boot = new["metrics"].get("boot_id")
        if previous_boot and boot and boot != previous_boot:
            self._event(generation, "environment", "检测到系统启动标识变化", change="boot_id", attribution="unknown")
        before = {f["path"]: f for f in old.get("files", [])}
        for entry in new["files"]:
            previous = before.get(entry["path"], {})
            if previous.get("fingerprint") and entry.get("fingerprint") and previous["fingerprint"] != entry["fingerprint"]:
                self._event(generation, "environment", "监测文件内容发生变化", path=entry["path"], before=previous["fingerprint"], after=entry["fingerprint"], attribution="unknown")
        old_sessions, new_sessions = old.get("sessions", {}), new["sessions"]
        if old_sessions.get("source") == new_sessions["source"] == "who":
            left = {s["identity"]: s for s in old_sessions["rows"]}
            right = {s["identity"]: s for s in new_sessions["rows"]}
            for keys, title, source in ((right.keys() - left.keys(), "系统登录记录新增", right), (left.keys() - right.keys(), "系统登录记录消失", left)):
                for key in sorted(keys):
                    self._event(generation, "session", title, session=source[key])

    def _logs(self, generation, raw, record, redactor):
        for index, path in enumerate(record["settings"]["log_paths"]):
            if raw.get(f"log_status_{index}") != "ok":
                continue
            try:
                identity, start, end, gap = raw[f"log_meta_{index}"].split("|")
                start, end = int(start), int(end)
                payload = base64.b64decode(re.sub(r"\s", "", raw[f"log_data_{index}"]), validate=True)
                if not 0 <= start <= end or len(payload) > 8192 or len(payload) != end - start:
                    continue
            except (KeyError, ValueError):
                continue
            old = record["cursors"].get(path, {})
            if gap == "1":
                self._event(generation, "log_gap", "日志为最近片段，可能存在未采集内容", path=path, initial=not bool(old))
            key = (generation, path)
            previous = self.fragments.pop(key, None)
            continuous = gap == "0" and old.get("identity") == identity and old.get("offset") == start
            prefix = previous if continuous and previous is not None else b""
            lines = (prefix + payload).split(b"\n")
            pending = lines.pop()
            discard = gap == "1" and start > 0 or continuous and old.get("partial") and previous is None
            if discard and lines:
                lines.pop(0)  # Drop a potentially truncated first line.
                discard = False
            if len(lines) > 100:
                self._event(generation, "log_gap", "本次日志条数超过显示上限，仅保留最近 100 行", path=path)
            for line in lines[-100:]:
                if line.strip():
                    self._event(generation, "log", safe_text(line.decode("utf-8", errors="replace"), redactor), path=path, attribution="not_inferred", remote_timestamp="see_original_line")
            if not discard and len(pending) <= 8192:
                self.fragments[key] = pending
            record["cursors"][path] = {"identity": identity, "offset": end, "partial": bool(pending)}

    async def close(self):
        pending = ([self.scheduler] if self.scheduler else []) + list(self.tasks.values())
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        self.tasks.clear()
        self.fragments.clear()

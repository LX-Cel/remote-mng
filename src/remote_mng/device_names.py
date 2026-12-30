"""Local display names. Only a stable alias and its reviewed generation address a device."""
import re
from types import MappingProxyType
import unicodedata

from .errors import RemoteError


def display_name(value):
    if isinstance(value, str):
        title = unicodedata.normalize("NFC", value.strip())
        if 1 <= len(title) <= 80 and title.isprintable():
            return title
    raise RemoteError("invalid_display_name", "请填写 1 到 80 个可显示的字符。")


def script_name(title):
    """Only on creation. Existing aliases never change, even after a rename."""
    alias = re.sub(r"[^\w.-]+", "-", title)
    if alias.startswith("-"):
        # Leading hyphens (e.g. ::1) must never become command-line options.
        alias = ("ipv6" if ":" in title else "device") + alias
    return alias[:80]


class DeviceNames:
    def __init__(self, lifecycle):
        self.lifecycle = lifecycle
        self.db = lifecycle.db
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS device_names (
                generation TEXT PRIMARY KEY, display_name TEXT NOT NULL);
            CREATE TRIGGER IF NOT EXISTS retire_device_name
                AFTER UPDATE OF present ON target_generations
                WHEN OLD.present=1 AND NEW.present=0
                BEGIN DELETE FROM device_names WHERE generation=OLD.generation; END;
        """)
        # One snapshot for the manager, independent of the size of its archives.
        self._labels = MappingProxyType(dict(self.db.execute("SELECT generation, display_name FROM device_names")))

    def update_label(self, generation, title=None):
        # Workflow directory readers can outlive a rename on a worker thread.
        # Publish once per change so SQL projection and redaction share a snapshot.
        if self._labels.get(generation) == title:
            return
        labels = self._labels.copy()
        if title is None:
            labels.pop(generation)
        else:
            labels[generation] = title
        self._labels = MappingProxyType(labels)

    def labels(self):
        return self._labels

    def matching_generations(self, query):
        key = query.casefold()
        return [generation for generation, title in self.labels().items() if key in title.casefold()] if key else []

    def annotate(self, rows):
        labels = self.labels()
        for row in rows:
            if title := labels.get(row.get("target_generation")):
                row["display_name"] = title
        return rows

    def check_title(self, name, title):
        key = title.casefold()
        labels = self.labels()
        for alias, generation in self.db.execute("SELECT name, generation FROM target_generations WHERE present=1"):
            if alias != name and key in {alias.casefold(), labels.get(generation, "").casefold()}:
                raise RemoteError("display_name_exists", "另一台设备正在使用这个名称。")

    def rename(self, name, params):
        title = display_name(params.get("display_name"))
        generation = params.get("expected_target_generation")
        with self.lifecycle.config.lock:
            self.lifecycle.require(name, generation)
            previous = self.labels().get(generation, name)
            if previous != title:
                if params.get("expected_display_name", previous) != previous:
                    raise RemoteError("display_name_changed", "设备已改名，请查看最新名称。", {
                        "name": name, "target_generation": generation, "current_display_name": previous,
                    })
                self.check_title(name, title)
                with self.db:
                    if title == name:
                        self.db.execute("DELETE FROM device_names WHERE generation=?", (generation,))
                    else:
                        self.db.execute("INSERT OR REPLACE INTO device_names VALUES (?,?)", (generation, title))
                self.update_label(generation, None if title == name else title)
            return {"name": name, "target_generation": generation, "display_name": title,
                    "previous_display_name": previous, "changed": title != previous}

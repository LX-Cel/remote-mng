"""Preview and reclaim completed standalone operation logs, keeping their byte cursors."""
import asyncio
from collections import Counter
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time

from .distribution import _safe_path
from .errors import RemoteError


_LOG = re.compile(r"([a-f0-9]{32})\.(stdout|stderr)(?:\.(\d+))?\.log\Z")


def _eligible_ids(db, cutoff):
    # A completed direct operation can later be associated with a task by its request ID.
    return {row[0] for row in db.execute("""
            WITH linked(id) AS (
                SELECT json_extract(data,'$.resource.id') FROM taskbook_steps
                UNION SELECT json_extract(data,'$.resource.operation_id') FROM taskbook_steps
            )
            SELECT id FROM records WHERE kind IN ('exec','transfer')
              AND json_extract(data,'$.state') IN ('succeeded','failed')
              AND json_extract(data,'$.finished_at') < ?
              AND id NOT IN (SELECT id FROM linked WHERE id IS NOT NULL)
        """, (cutoff,))}


def _inventory(home, keep_days):
    cutoff = time.time() - keep_days * 86400
    with closing(sqlite3.connect((home / "state.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
        candidates = _eligible_ids(db, cutoff)
    usage = Counter()
    logs = {}
    for directory, children, files in os.walk(home, followlinks=False):
        root = Path(directory)
        children[:] = [name for name in children if not _linked(root / name)]
        for name in files:
            path = root / name
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode) or _reparse(info):
                continue
            area = path.relative_to(home).parts[0]
            usage[area if root != home else "state_files"] += info.st_size
            if root == home / "logs" and (match := _LOG.fullmatch(name)) and match[1] in candidates:
                key = (match[1], match[2])
                logs.setdefault(key, []).append((int(match[3] or 0), name, info.st_size, info.st_mtime_ns))
    files = []
    for key, generations in sorted(logs.items()):
        # Normally Store has already removed older generations. Leave ambiguous
        # leftovers untouched, so an interrupted cleanup can be recovered by Store.
        if len(generations) == 1 and generations[0][2]:
            files.append((*key, *generations[0]))
    return dict(usage), files


def _reparse(info):
    return getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT


def _linked(path):
    try:
        info = path.lstat()
        return stat.S_ISLNK(info.st_mode) or _reparse(info)
    except FileNotFoundError:
        return True


class LocalStorage:
    def __init__(self, store):
        self.store = store
        self.lock = asyncio.Lock()

    async def cleanup(self, keep_days=30, apply=False, expected_plan=None):
        if type(keep_days) is not int or not 1 <= keep_days <= 3650 or type(apply) is not bool:
            raise RemoteError("invalid_params", "Choose a retention period between 1 and 3650 days")
        async with self.lock:
            home = self.store.home.absolute()
            _safe_path(home / "logs")
            _safe_path(home / "state.sqlite3")
            usage, files = await asyncio.to_thread(_inventory, home, keep_days)
            plan = hashlib.sha256(json.dumps([str(home), keep_days, files]).encode()).hexdigest()
            result = {"plan_id": plan, "keep_days": keep_days, "bytes_by_area": usage,
                      "total_bytes": sum(usage.values()), "eligible_streams": len(files),
                      "eligible_bytes": sum(item[4] for item in files),
                      "examples": [{"id": row[0], "stream": row[1], "bytes": row[4]} for row in files[:20]]}
            if not apply:
                return {**result, "applied": False}
            if expected_plan != plan:
                raise RemoteError("storage_plan_changed", "Refresh the local storage preview before applying cleanup")
            released = 0
            db = self.store.db
            previous_revision = None
            eligible = set()
            for offset in range(0, len(files), 64):
                # Holding the writer reservation and yielding only between batches
                # orders task attachment and log disposal even for another SQLite writer.
                db.execute("BEGIN IMMEDIATE")
                try:
                    revision = (db.total_changes, db.execute("PRAGMA data_version").fetchone()[0])
                    if previous_revision != revision:
                        eligible = _eligible_ids(db, time.time() - keep_days * 86400)
                        previous_revision = revision
                    batch = files[offset:offset + 64]
                    if any(row[0] not in eligible for row in batch):
                        raise RemoteError("storage_plan_changed", "An operation is now protected; refresh the preview")
                    for row in batch:
                        self._release_stream(*row)
                        released += row[4]
                except RemoteError as exc:
                    exc.details["released_bytes"] = released
                    raise
                finally:
                    db.rollback()  # Only a reservation, no database writes.
                if offset + len(batch) < len(files):
                    await asyncio.sleep(0)
            return {**result, "applied": True, "released_bytes": released}

    def _release_stream(self, id, stream, base, name, size, changed):
        path = self.store.logs_dir / name
        _safe_path(path)
        try:
            info = path.lstat()
        except FileNotFoundError:
            info = None
        if (info is None or not stat.S_ISREG(info.st_mode) or _reparse(info)
                or (info.st_size, info.st_mtime_ns) != (size, changed)):
            raise RemoteError("storage_plan_changed", "A log changed; refresh the preview", {"operation_id": id})
        # Publish the cursor before unlinking. After a crash Store selects
        # the highest complete generation and still reports the output gap.
        marker = self.store.logs_dir / f"{id}.{stream}.{base + size}.log"
        try:
            marker.touch(mode=0o600, exist_ok=False)
            try:
                path.unlink()
            except OSError:
                marker.unlink(missing_ok=True)
                raise
        except OSError as exc:
            raise RemoteError("storage_cleanup_interrupted", "Recheck local storage before continuing",
                              {"operation_id": id}) from exc
        self.store._logs.pop((id, stream), None)

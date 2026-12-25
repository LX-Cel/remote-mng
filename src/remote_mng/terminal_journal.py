"""Bounded write-ahead reservations for the local terminal's typing bursts."""

import asyncio
from contextlib import closing
from functools import partial
import logging
import re
import secrets
import sqlite3


# Each stream has a random prefix and a monotonically increasing index.
# These identify requests, never a writer or an authorization to send.
_KEY = re.compile(r"(key-[0-9a-f]{32})-([0-9a-f]{2}|[1-9a-f][0-9a-f]{2,7})")
_WINDOW = 64
_RENEW_AFTER = 32
_GAP = 0.012
_IDLE = 0.75
_REUSE_SECONDS = 0.75
_REUSE_FRAMES = 4096


def _checkpoint(path):
    """Return the fully copied WAL frame count, or zero if not confirmed."""
    with closing(sqlite3.connect(path, timeout=0)) as db:
        db.execute("PRAGMA synchronous=FULL")
        busy, frames, copied = db.execute("PRAGMA main.wal_checkpoint(PASSIVE)").fetchone()
        return frames if not busy and frames > 0 and frames == copied else 0


class TypingJournal:
    """Keep disk barriers off the path of successive printable keystrokes.

    The regular connection commits a reservation *before* any bytes in a
    range. Separate, serial WAL transactions still commit each actual intent,
    generation, receipt and timeline entry. They survive a process crash.
    If power fails before the next full sync, the durable reservation covers
    any missing tail as unknown. No live lease survives a manager restart.
    """

    def __init__(self, store):
        self.store = store
        self.db = store.db
        self.writer = None
        self.syncing = None
        self._reusable = None
        self.path = store.home / "state.sqlite3"
        self.windows = {}
        self.pending = {}
        self.enabled = (
            self.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            and self.db.execute("PRAGMA synchronous").fetchone()[0] >= 2
        )
        with self.db:
            self.db.execute("""CREATE TABLE IF NOT EXISTS terminal_typing_windows (
                session_id TEXT PRIMARY KEY, prefix TEXT NOT NULL, epoch REAL NOT NULL, first_key INTEGER NOT NULL)""")

    def _connect(self):
        # Both handles stay on the manager thread. No transactions span an
        # await. In particular, never change the primary connection's policy.
        db = sqlite3.connect(self.path, timeout=0)
        try:
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                raise sqlite3.OperationalError("WAL unavailable")
            db.execute("PRAGMA synchronous=NORMAL")
            db.execute("PRAGMA wal_autocheckpoint=0")
        except Exception:
            db.close()
            raise
        self.writer = db

    def _reserve(self, sid, epoch, prefix, index=0):
        if not self.enabled:
            return False
        window = self.windows.get(sid)
        if window and window[:2] == (prefix, epoch):
            if index < window[2]:
                return False
            if index < window[3]:
                return True
        elif index >= _WINDOW:
            return False
        try:
            if not self.writer:
                self._connect()
            with self.db:
                self.db.execute(
                    "INSERT OR REPLACE INTO terminal_typing_windows VALUES (?,?,?,?)",
                    (sid, prefix, epoch, index),
                )
            if timer := self.pending.pop(sid, None):
                timer.cancel()
            self.windows[sid] = (prefix, epoch, index, index + _WINDOW)
            return True
        except sqlite3.Error:
            # No input has been recorded or dispatched. Use the regular path.
            self.enabled = False
            return False

    def prepare(self, session, tab):
        if not session.token or session.controller != "developer:" + tab:
            return None
        epoch = self.store.get(session.id).get("control_changed_at")
        prefix = "key-" + secrets.token_hex(16)
        if epoch is not None and self._reserve(session.id, epoch, prefix):
            return prefix
        return None

    def heartbeat_connection(self):
        """Routine liveness only. Never start or extend a typing window here."""
        return self.writer if self.enabled and self.pending else self.db

    def heartbeat(self, record):
        """Save a lease refresh or its audit entry without stalling live input."""
        # A renewal never changes the writer, epoch or handoff decision. It
        # can share an already scheduled sync, including on a background tab.
        # During a typing pause a live writer schedules its own sync. Otherwise
        # a five-second renewal can block the next key on two disk barriers.
        sid = record["id"]
        window = self.windows.get(sid)
        if (
            self.enabled
            and window
            and window[1] == record.get("control_changed_at")
            and sid not in self.pending
        ):
            self.pending[sid] = asyncio.get_running_loop().call_later(_IDLE, self._flush, sid, window[2])
        if self.heartbeat_connection() is self.writer:
            try:
                with self.writer:
                    return self.store.write_record(record, db=self.writer)
            except sqlite3.Error:
                self.enabled = False
                if self.writer.in_transaction:
                    raise
        return self.store.put(record)

    def connection(self, sid, epoch, rid, data):
        if len(data) != 1 or not data.isprintable() or not (match := _KEY.fullmatch(rid)):
            return self.db
        index = int(match[2], 16)
        if not self._reserve(sid, epoch, match[1], index):
            return self.db
        if previous := self.pending.get(sid):
            previous.cancel()
        # Move the 64-key range *between* keystrokes. An uninterrupted burst
        # still hits a mandatory full commit before the first uncovered key.
        delay = _GAP if index + 1 - self.windows[sid][2] >= _RENEW_AFTER else _IDLE
        loop = asyncio.get_running_loop()
        self.pending[sid] = loop.call_later(delay, self._flush, sid, index + 1)
        if self._reusable:
            # The intent commits synchronously before yielding to this loop.
            loop.call_soon(self._allow_restart)
        return self.writer

    def _allow_restart(self):
        if self._reusable:
            pin, timer = self._reusable
            self._reusable = None
            timer.cancel()
            pin.close()

    def _flush(self, sid, first_key):
        self.pending.pop(sid, None)
        self._allow_restart()
        loop = asyncio.get_running_loop()
        if self.syncing is not None:
            # One checkpoint across all sessions. A newer keystroke or
            # release may supersede this timer before the worker finishes.
            self.pending[sid] = loop.call_later(0.05, self._flush, sid, first_key)
            return
        prefix, epoch, previous, limit = self.windows[sid]
        # Use only the intersection of the old and new ranges until the
        # checkpoint proves the new one durable. Crossing the *old* limit
        # still forces a synchronous reservation before any wire I/O.
        self.windows[sid] = window = (prefix, epoch, first_key, limit)
        pin = None
        try:
            if sqlite3.threadsafety and self.enabled:
                with self.writer:
                    # This must write a new WAL frame even for an idle renewal
                    # where first_key has not changed since the last checkpoint.
                    self.writer.execute(
                        "INSERT OR REPLACE INTO terminal_typing_windows VALUES (?,?,?,?)",
                        (sid, prefix, epoch, first_key),
                    )
                # Pin the freshly written WAL snapshot until the sole passive
                # checkpointer has finished. In particular, older SQLite builds
                # must never race a WAL reset against a starting checkpoint.
                pin = sqlite3.connect(self.path, timeout=0)
                pin.execute("BEGIN")
                row = pin.execute(
                    "SELECT first_key FROM terminal_typing_windows WHERE session_id=?", (sid,)
                ).fetchone()
                if not row or row[0] != first_key:
                    raise sqlite3.OperationalError("Typing reservation snapshot unavailable")
                self.syncing = loop.run_in_executor(None, _checkpoint, self.path)
                self.syncing.add_done_callback(
                    partial(self._complete, sid, window, pin, first_key > previous)
                )
                return
        except (sqlite3.Error, RuntimeError):
            if pin is not None:
                pin.close()
        self._advance(sid, window, confirmed=False)

    def _complete(self, sid, window, pin, advanced, future):
        self.syncing = None
        frames = 0
        try:
            frames = future.result()
        except (sqlite3.Error, asyncio.CancelledError):
            pass
        finally:
            # Restarting a completely copied WAL can sync its new header on
            # the next key. Briefly keep the snapshot through that append
            # even if typing paused. A lease refresh alone must not hold a
            # reader open. Never extend the snapshot into a new checkpoint.
            if (
                advanced
                and 0 < frames < _REUSE_FRAMES
                and self.enabled
                and self.windows.get(sid) is window
                and sid not in self.pending
            ):
                timer = asyncio.get_running_loop().call_later(_REUSE_SECONDS, self._allow_restart)
                self._reusable = pin, timer
            else:
                pin.close()
        if self.windows.get(sid) is window:
            self._advance(sid, window, confirmed=bool(frames))

    def _advance(self, sid, window, confirmed):
        prefix, epoch, first_key, _ = window
        if not confirmed:
            # Busy, partial or unavailable checkpoint. Replace even if the
            # value is unchanged, so the primary connection forces a commit.
            try:
                with self.db:
                    self.db.execute(
                        "INSERT OR REPLACE INTO terminal_typing_windows VALUES (?,?,?,?)",
                        (sid, prefix, epoch, first_key),
                    )
            except sqlite3.Error:
                self.enabled = False
                logging.getLogger(__name__).warning(
                    "Terminal journal sync failed; retaining the original reservation"
                )
                return
        self.windows[sid] = (prefix, epoch, first_key, first_key + _WINDOW)

    def release(self, sid):
        self._allow_restart()
        if timer := self.pending.pop(sid, None):
            timer.cancel()
        if not self.windows.pop(sid, None):
            return
        try:
            with self.db:
                self.db.execute("DELETE FROM terminal_typing_windows WHERE session_id=?", (sid,))
        except sqlite3.Error:
            self.enabled = False
            logging.getLogger(__name__).warning(
                "Terminal journal cleanup failed; retaining the original reservation"
            )

    def interrupted(self, sid, rid):
        match = isinstance(rid, str) and _KEY.fullmatch(rid)
        return bool(
            match
            and self.db.execute(
                """SELECT 1 FROM terminal_typing_windows AS w
            JOIN records AS r ON r.id=w.session_id
            WHERE w.session_id=? AND w.prefix=? AND ? BETWEEN w.first_key AND w.first_key+?-1
            AND json_extract(r.data,'$.reason')='local_manager_restarted'""",
                (sid, match[1], int(match[2], 16), _WINDOW),
            ).fetchone()
        )

    async def close(self):
        for sid in tuple(self.windows):
            self.release(sid)
        if self.syncing is not None:
            await asyncio.wait({self.syncing})
        if self.writer:
            self.writer.close()
            self.writer = None

"""Durable operation records and bounded, byte-addressable output."""
import base64
import codecs
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import time
import uuid

from .errors import RemoteError, business_input_not_sent

_OPERATION_KINDS = ("exec", "transfer", "job_reference", "session_step", "session_exec")


def readonly_database_uri(path: Path) -> str:
    return path.as_uri() + "?mode=ro"


def open_readonly_database(path: Path):
    """Open an existing database for reading and close it at context exit."""
    return closing(sqlite3.connect(readonly_database_uri(path), uri=True))


class Store:
    def __init__(self, home):
        self.home = home
        self.logs_dir = home / "logs"
        self.logs_dir.mkdir(mode=0o700, exist_ok=True)
        self._logs = {}
        self.record_binding = None
        self.max_log_bytes = 64 * 1024 * 1024
        self.db = sqlite3.connect(home / "state.sqlite3")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS records (id TEXT PRIMARY KEY, kind TEXT, data TEXT)")
        self.db.execute("CREATE INDEX IF NOT EXISTS records_kind ON records(kind)")
        self.db.execute("""CREATE INDEX IF NOT EXISTS records_job_binding ON records(
            json_extract(data,'$.target_generation'), json_extract(data,'$.target'), json_extract(data,'$.job_id')
        ) WHERE kind='job_reference'""")
        self.db.execute("""CREATE INDEX IF NOT EXISTS records_session_state
            ON records(json_extract(data,'$.state')) WHERE kind='session'""")
        self.db.execute("""CREATE INDEX IF NOT EXISTS records_session_exec_nonce ON records(
            json_extract(data,'$.session_id'), json_extract(data,'$.nonce')) WHERE kind='session_exec'""")
        self.db.execute("""CREATE INDEX IF NOT EXISTS records_observed_job ON records(
            json_extract(data,'$.target_generation'),json_extract(data,'$.target'),json_extract(data,'$.job_id'),
            json_extract(data,'$.observed_at') DESC,json_extract(data,'$.created_at'),id)
            WHERE kind='job_reference' AND json_extract(data,'$.observed_at') IS NOT NULL""")
        self.db.execute("""CREATE INDEX IF NOT EXISTS records_check_kind_binding ON records(
            kind, json_extract(data,'$.target'), json_extract(data,'$.target_generation'), json_extract(data,'$.target_config_fingerprint')
        ) WHERE kind IN ('target_inspection','storage_health')""")
        self.db.execute("CREATE TABLE IF NOT EXISTS state_migrations (name TEXT PRIMARY KEY)")
        self.db.execute("""CREATE INDEX IF NOT EXISTS records_by_state ON records(json_extract(data,'$.state'),kind)""")
        self.db.execute("""CREATE INDEX IF NOT EXISTS records_job_target_id ON records(
            json_extract(data,'$.target'),json_extract(data,'$.job_id')) WHERE kind='job_reference'""")
        self.db.execute("""CREATE INDEX IF NOT EXISTS records_file_owner ON records(json_extract(data,'$.operation_id'))
            WHERE kind='console_file_request'""")
        self.db.execute("""CREATE INDEX IF NOT EXISTS records_file_history ON records(
            json_extract(data,'$.created_at') DESC, id DESC) WHERE kind='transfer'
            OR (kind='console_file_request' AND json_extract(data,'$.operation_id') IS NULL)""")
        self.db.commit()
        candidates = self.db.execute("""SELECT data FROM records WHERE json_extract(data,'$.state') IN ('running','pending','open')
            OR (kind='session' AND json_extract(data,'$.state') IN ('closing','close_failed'))
            OR (kind='helper_storage_plan' AND json_extract(data,'$.state')='applying')
            OR (kind='job_reference' AND json_extract(data,'$.state')='unknown'
                AND COALESCE(json_extract(data,'$.result'),'') IN ('','{}','[]',0) AND
                (json_extract(data,'$.error.details.business_input')='not_sent' OR
                 json_extract(data,'$.error.details.diagnostic.business_input')='not_sent'))""").fetchall()
        for raw, in candidates:
            record = json.loads(raw)
            if record.get("state") in ("running", "pending", "open") or (
                    record["kind"] == "session" and record["state"] in {"closing", "close_failed"}) or (
                    record.get("kind") == "helper_storage_plan" and record.get("state") == "applying"):
                # A reserved session ID can exist before the transport confirms opening.
                confirmed_session = record["kind"] == "session" and record["state"] in {"open", "closing", "close_failed"}
                fields = {"reason": "local_manager_restarted"}
                if confirmed_session:
                    shutdown = (record.get("disconnect") or {}).get("code") == "update_shutdown"
                    fields.update(reason="update_shutdown" if shutdown else "local_manager_restarted",
                                  finished_at=time.time(), disconnect=record["disconnect"] if shutdown else {
                        "code": "local_manager_restarted", "message": "The local manager restarted", "at": time.time()})
                self.update(record["id"], state="disconnected" if confirmed_session else "unknown", **fields)
            elif (record.get("kind") == "job_reference" and record.get("state") == "unknown"
                    and not record.get("result") and business_input_not_sent(record.get("error", {}))):
                self.update(record["id"], state="failed")

    def put(self, record):
        with self.db:
            return self.write_record(record)

    def write_record(self, record, *, db=None):
        """Write within the caller's transaction, for records sharing a state transition."""
        record = dict(record)
        if self.record_binding:
            record = self.record_binding(record)
        record.setdefault("created_at", time.time())
        record["updated_at"] = time.time()
        record["status"] = record.get("state")
        connection = self.db if db is None else db
        connection.execute("INSERT OR REPLACE INTO records VALUES (?,?,?)",
                           (record["id"], record["kind"], json.dumps(record, ensure_ascii=False)))
        return record

    def get(self, id):
        row = self.db.execute("SELECT data FROM records WHERE id=?", (id,)).fetchone()
        if row is None:
            raise RemoteError("not_found", f"Unknown operation or session: {id}")
        return json.loads(row[0])

    def list(self, kind=None, *, limit=-1):
        if kind:
            rows = self.db.execute("SELECT data FROM records WHERE kind=? ORDER BY rowid DESC LIMIT ?", (kind, limit))
        else:
            rows = self.db.execute("SELECT data FROM records ORDER BY rowid DESC LIMIT ?", (limit,))
        return [json.loads(row[0]) for row in rows]

    def session_page(self, active_ids, *, query="", offset=0, limit=25, matching_generations=()):
        """Keep every live connection visible while paging historical records."""
        live = """(id IN (SELECT value FROM json_each(?)) OR
            json_extract(data,'$.state') IN ('open','closing','pending','close_failed'))"""
        search = """instr(lower(COALESCE(json_extract(data,'$.target'),'') || ' ' || id || ' ' ||
            COALESCE(json_extract(data,'$.created_by.name'),'') || ' ' ||
            COALESCE(json_extract(data,'$.created_by.id'),'') || ' ' ||
            COALESCE(json_extract(data,'$.controller_source.name'),'') || ' ' ||
            COALESCE(json_extract(data,'$.controller_source.id'),'')), lower(?)) > 0"""
        terms = (query,)
        if matching_generations:
            search = f"({search} OR json_extract(data,'$.target_generation') IN (SELECT value FROM json_each(?)))"
            terms = (query, json.dumps(matching_generations))
        identifiers = json.dumps(list(active_ids))
        rows = self.db.execute(f"""SELECT
            COALESCE(sum({live}),0), count(*) - COALESCE(sum({live}),0),
            COALESCE(sum({live} AND {search}),0), COALESCE(sum(NOT {live} AND {search}),0)
            FROM records WHERE kind='session'""",
            (identifiers, identifiers, identifiers, *terms, identifiers, *terms)).fetchone()
        active = self.db.execute(f"SELECT data FROM records WHERE kind='session' AND {live} AND {search} ORDER BY rowid DESC",
                                 (identifiers, *terms))
        history = self.db.execute(f"SELECT data FROM records WHERE kind='session' AND NOT {live} AND {search} ORDER BY rowid DESC LIMIT ? OFFSET ?",
                                  (identifiers, *terms, limit, offset))
        return {"active": [json.loads(row[0]) for row in active], "history": [json.loads(row[0]) for row in history],
                "active_total": rows[0], "history_total": rows[1], "matched_active": rows[2], "matched_history": rows[3],
                "offset": offset, "limit": limit, "next_offset": offset + limit if offset + limit < rows[3] else None}

    def job_references(self, target, job_id, generation):
        rows = self.db.execute("""SELECT data FROM records WHERE kind='job_reference'
            AND json_extract(data,'$.target_generation')=? AND json_extract(data,'$.target')=?
            AND json_extract(data,'$.job_id')=? ORDER BY rowid DESC""", (generation, target, job_id))
        return [json.loads(row[0]) for row in rows]

    def operation_records(self, limit=-1):
        kinds = ",".join("?" for _ in _OPERATION_KINDS)
        rows = self.db.execute(f"SELECT data FROM records WHERE kind IN ({kinds}) ORDER BY rowid DESC LIMIT ?",
                               (*_OPERATION_KINDS, limit))
        return [json.loads(row[0]) for row in rows]

    def activity_counts(self):
        kinds = ",".join("?" for _ in _OPERATION_KINDS)
        row = self.db.execute(f"""SELECT
            (SELECT count(*) FROM records WHERE kind IN ({kinds})),
            (SELECT count(*) FROM records WHERE kind='session'),
            (SELECT count(*) FROM records WHERE kind='session' AND json_extract(data,'$.state')='open')""",
                              _OPERATION_KINDS).fetchone()
        return dict(zip(("operations_total", "sessions_total", "active_sessions"), row))

    def latest_target_checks(self, bindings, *, compact=False):
        fields = ("json_object('state',json_extract(r.data,'$.state'),'checked_at',json_extract(r.data,'$.checked_at'),"
                  "'environment',json_extract(r.data,'$.environment'))" if compact else "r.data")
        rows = self.db.execute(f"""WITH types(kind) AS (VALUES('target_inspection'),('storage_health'))
            SELECT json_extract(b.value,'$[0]'), types.kind, (
                SELECT {fields} FROM records r WHERE r.kind=types.kind AND r.kind IN ('target_inspection','storage_health')
                  AND json_extract(r.data,'$.target')=json_extract(b.value,'$[0]')
                  AND json_extract(r.data,'$.target_generation')=json_extract(b.value,'$[1]')
                  AND json_extract(r.data,'$.target_config_fingerprint')=json_extract(b.value,'$[2]')
                ORDER BY r.rowid DESC LIMIT 1
            ) FROM json_each(?) b CROSS JOIN types""", (json.dumps(bindings),))
        return {(target, kind): json.loads(data) for target, kind, data in rows if data is not None}

    def update(self, id, **fields):
        record = self.get(id)
        record.update(fields)
        return self.put(record)

    def path(self, id, stream="stdout"):
        self.get(id)  # Only stored opaque IDs can become paths.
        if stream not in ("stdout", "stderr"):
            raise RemoteError("invalid_stream", "Stream must be stdout or stderr")
        return self.logs_dir / f"{id}.{stream}.log"

    def _log(self, id, stream):
        legacy = self.path(id, stream)
        key = (id, stream)
        if key not in self._logs:
            # The filename commits the logical offset with the retained bytes.
            # If shutdown interrupted removal of the older file, the newest
            # complete generation wins. Temporary files are never readable logs.
            generations = []
            for candidate in self.logs_dir.glob(f"{id}.{stream}.*.log"):
                suffix = candidate.name[len(f"{id}.{stream}."):-4]
                if suffix.isdigit():
                    generations.append((int(suffix), candidate))
            if generations:
                base, path = max(generations)
                for _, old in generations:
                    if old != path:
                        old.unlink(missing_ok=True)
                legacy.unlink(missing_ok=True)
            else:
                base, path = 0, legacy
            self._logs[key] = (base, path)
        return self._logs[key]

    def append(self, id, data, stream="stdout"):
        base, path = self._log(id, stream)
        payload = data.encode("utf-8") if isinstance(data, str) else data
        max_bytes = max(4, int(os.environ.get("RMG_MAX_LOG_BYTES", self.max_log_bytes)))
        retained = path.stat().st_size if path.exists() else 0
        end = base + retained + len(payload)
        if retained + len(payload) <= max_bytes:
            with path.open("ab") as out:
                out.write(payload)
        else:
            # Keep half the capacity when rotating, amortizing a large copy
            # across many small terminal reads instead of rewriting it per read.
            keep = max(4, max_bytes // 2)
            tail = payload[-keep:]
            if len(tail) < keep and path.exists():
                with path.open("rb") as src:
                    src.seek(max(0, retained - (keep - len(tail))))
                    tail = src.read() + tail
            # Retention must not begin in the middle of a UTF-8 code point.
            skip = 0
            while skip < len(tail) and 0x80 <= tail[skip] <= 0xBF:
                skip += 1
            tail = tail[skip:]
            next_base = end - len(tail)
            next_path = self.logs_dir / f"{id}.{stream}.{next_base}.log"
            temporary = self.logs_dir / f"{id}.{stream}.{uuid.uuid4().hex}.tmp"
            try:
                with temporary.open("wb") as out:
                    out.write(tail)
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(temporary, next_path)
            finally:
                temporary.unlink(missing_ok=True)
            self._logs[(id, stream)] = (next_base, next_path)
            path.unlink(missing_ok=True)
            self.update(id, log_truncated=True)
        return end

    def size(self, id, stream="stdout"):
        base, path = self._log(id, stream)
        return base + (path.stat().st_size if path.exists() else 0)

    def read(self, id, stream="stdout", offset=0, limit=65536):
        if not isinstance(offset, int) or offset < 0 or not isinstance(limit, int) or not 1 <= limit <= 262144:
            raise RemoteError("invalid_range", "offset must be >= 0; limit must be 1..262144 bytes")
        base, path = self._log(id, stream)
        size = self.size(id, stream)
        if offset > size:
            raise RemoteError("invalid_offset", "Offset is past the current output", {"size": size})
        requested_offset = offset
        offset = max(offset, base)
        data = b""
        if path.exists():
            with path.open("rb") as src:
                src.seek(offset - base)
                data = src.read(limit)
                # Logs are UTF-8 text. Never split a code point across cursor pages.
                decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
                decoder.decode(data, final=False)
                tail = decoder.getstate()[0]
                if tail:
                    if len(tail) < len(data):
                        data = data[:-len(tail)]
                    else:
                        # A request smaller than one code point may consume up to 3 extra bytes.
                        for _ in range(3):
                            extra = src.read(1)
                            if not extra:
                                break
                            data += extra
                            decoder.decode(extra, final=False)
                            if not decoder.getstate()[0]:
                                break
        end = offset + len(data)
        record = self.get(id)
        return {"id": id, "stream": stream, "data": data.decode("utf-8", errors="replace"),
                "data_base64": base64.b64encode(data).decode(), "offset": offset, "next_offset": end,
                "requested_offset": requested_offset, "base_offset": base, "gap": requested_offset < base,
                "eof": end >= size, "truncated": end < size,
                "log_truncated": base > 0 or record.get("log_truncated", False), "snapshot_size": size,
                "state": record["state"]}

    def close(self):
        self.db.close()

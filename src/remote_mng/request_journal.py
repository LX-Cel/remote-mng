"""Local, pre-dispatch lookup of direct requests from independent CLI/MCP processes."""
import hashlib
import json
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager

from .errors import RemoteError
from .session_identity import session_source
from .start_requests import start_resource_id, validate_relay_bindings


STARTS = {"exec.start": "exec", "transfer.start": "transfer", "file.relay": "transfer",
          "session.open": "session", "job.start": "job"}


@contextmanager
def _journal(runtime):
    try:
        with closing(sqlite3.connect(runtime / "start-requests.sqlite3", timeout=10)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS starts (
                request_id TEXT PRIMARY KEY, source_kind TEXT NOT NULL, client_id TEXT NOT NULL,
                client_name TEXT, kind TEXT NOT NULL, target TEXT NOT NULL, created_at REAL NOT NULL,
                intent_hash TEXT NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS starts_by_caller ON starts(source_kind,client_id,created_at DESC,request_id)")
            yield db
    except sqlite3.Error as exc:
        raise RemoteError("request_journal_unavailable", "Cannot access the local request journal",
                          {"advice": "Restore access to this installation's runtime directory and query the original request."}) from exc


def reserve(runtime, method, params, actor):
    if method == "file.relay":
        validate_relay_bindings(params)
    request_id = params.get("request_id")
    if request_id is None:
        request_id = uuid.uuid4().hex
    start_resource_id(request_id)
    kind = "shell" if method == "session.shared.run" else STARTS[method]
    target = params.get("target")
    if not isinstance(target, str) or not target:
        raise RemoteError("invalid_params", "A direct start requires a target")
    # Names are editable display labels. Only the stable caller ID and the business
    # parameters identify this intent. The index never stores command or file contents.
    defaults = {"env": {}, "controller": "agent", "direction": "upload", "protocol": "sftp",
                "overwrite": False, "recursive": False, "concurrency": 1, "resume": False}
    arguments = {k: v for k, v in params.items()
                 if k not in {"request_id", "source"} and v is not None and v != defaults.get(k)}
    try:
        encoded = json.dumps(arguments, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    except (ValueError, TypeError, RecursionError) as exc:
        raise RemoteError("invalid_params", "Start parameters must be valid JSON", {"business_input": "not_sent"}) from exc
    digest = hashlib.sha256(encoded).hexdigest()
    owner = (actor["kind"], actor["id"] or "")
    with _journal(runtime) as db:
        db.execute("""INSERT INTO starts VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(request_id) DO NOTHING""",
                   (request_id, *owner, actor["name"], kind, target, time.time(), digest))
        stored = db.execute("SELECT source_kind,client_id,kind,target,intent_hash FROM starts WHERE request_id=?",
                            (request_id,)).fetchone()
        if stored != (*owner, kind, target, digest):
            raise RemoteError("request_conflict", "The request ID already belongs to another caller or intent",
                              {"request_id": request_id, "business_input": "not_sent"})
    return request_id


def list_requests(runtime, actor, target=None, kind=None, limit=50, offset=0, client_id=None):
    if client_id is not None:
        actor = session_source({"kind": "agent", "id": client_id})
    if type(limit) is not int or not 1 <= limit <= 200 or type(offset) is not int or offset < 0:
        raise RemoteError("invalid_params", "Use a limit from 1 to 200 and a nonnegative offset")
    if kind is not None and kind not in (*STARTS.values(), "shell"):
        raise RemoteError("invalid_params", "Choose exec, transfer, session, shell or job")
    conditions = ["source_kind=?", "client_id=?"]
    values = [actor["kind"], actor["id"] or ""]
    for key, value in (("target", target), ("kind", kind)):
        if value is not None:
            conditions.append(key + "=?")
            values.append(value)
    with _journal(runtime) as db:
        rows = db.execute("SELECT request_id,kind,target,created_at,client_name FROM starts WHERE " +
                          " AND ".join(conditions) + " ORDER BY created_at DESC, request_id LIMIT ? OFFSET ?",
                          (*values, limit + 1, offset)).fetchall()
    return {"items": [{"request_id": rid, "kind": k, "target": t, "created_at": created,
                       "created_by": {**actor, "name": name}} for rid, k, t, created, name in rows[:limit]],
            "next_offset": offset + limit if len(rows) > limit else None}


def unconfirmed(runtime, request_id):
    with _journal(runtime) as db:
        row = db.execute("SELECT kind,target,created_at,source_kind,client_id,client_name FROM starts WHERE request_id=?",
                         (request_id,)).fetchone()
    if row is None:
        return None
    kind, target, created, actor, client_id, name = row
    return {"request_id": request_id, "kind": kind, "target": target, "created_at": created,
            "created_by": {"kind": actor, "id": client_id or None, "name": name},
            "state": "unknown", "reason": "manager_receipt_not_found",
            "advice": "This caller recorded the intent. Query this ID again to confirm dispatch; do not replay."}

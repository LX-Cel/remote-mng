"""Durable idempotency across daemon restarts, even after disabling or replacing a package."""
import json
import re
import time

from ..errors import RemoteError
from ..session_identity import request_actor
from .contract import encode
from .packages import sha


class Journal:
    def __init__(self, database):
        self.db = database
        with self.db:
            self.db.execute("""CREATE TABLE IF NOT EXISTS extension_runs(
                id TEXT PRIMARY KEY, signature TEXT NOT NULL, state TEXT NOT NULL, receipt TEXT NOT NULL)""")
            self.db.execute("CREATE INDEX IF NOT EXISTS extension_pending ON extension_runs(state)")
            rows = self.db.execute("SELECT receipt FROM extension_runs WHERE state='running'").fetchall()
            for (raw,) in rows:
                self.finish(json.loads(raw), "unknown", error={"code": "manager_restarted",
                            "message": "Execution ended without a confirmed reply. Do not replay it."})

    def lookup(self, request_id, signature=None):
        if not isinstance(request_id, str) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", request_id):
            raise RemoteError("invalid_params", "Use a stable request ID of 1 to 128 characters")
        row = self.db.execute("SELECT signature,receipt FROM extension_runs WHERE id=?", (request_id,)).fetchone()
        if row is None:
            if signature is not None:
                return None
            raise RemoteError("not_found", "No extension run matches that request ID")
        if signature and row[0] != signature:
            raise RemoteError("request_conflict", "That request ID belongs to another extension invocation")
        return json.loads(row[1])

    def start(self, request_id, signature, package, action, context, event):
        receipt = {"request_id": request_id, "action": action, "state": "running", "context": context,
                   "version": package.spec["version"], "sha256": package.digest, "actor": request_actor(),
                   "started_at": time.time(), "progress": 0}
        if event:
            receipt["event"] = event
        with self.db:
            self.db.execute("INSERT INTO extension_runs VALUES (?,?,?,?)",
                            (request_id, signature, receipt["state"], json.dumps(receipt)))
        return receipt

    def finish(self, receipt, state, **fields):
        result = {**receipt, **fields, "state": state, "finished_at": time.time()}
        with self.db:
            self.db.execute("UPDATE extension_runs SET state=?,receipt=? WHERE id=? AND state='running'",
                            (state, json.dumps(result), receipt["request_id"]))

    def history(self, limit=25):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise RemoteError("invalid_params", "Use a limit from 1 to 100")
        rows = self.db.execute("SELECT receipt FROM extension_runs ORDER BY rowid DESC LIMIT ?", (limit,))
        return {"runs": [{k: v for k, v in json.loads(raw).items() if k != "output"} for (raw,) in rows]}


def signature(*args):
    return sha(encode(args))

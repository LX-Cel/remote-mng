"""Read-only terminal observations and durable, content-free direct-input receipts."""
import asyncio
import hashlib
import hmac
import json
import math
import secrets
import time

from .errors import RemoteError
from .dashboard import _public


COMMAND_PREVIEW_LIMIT = 1024


def command_preview(text):
    """Bound already-redacted display text and make terminal/format controls visible."""
    pieces = []
    remaining = COMMAND_PREVIEW_LIMIT
    for char in text:
        piece = char if char.isprintable() else ascii(char)[1:-1]
        if len(piece) > remaining:
            return {"command": "".join(pieces), "command_truncated": True}
        pieces.append(piece)
        remaining -= len(piece)
    return {"command": "".join(pieces)}


def public_actor(actor):
    actor = dict(actor or {"kind": "unknown", "name": None, "id": None})
    if actor.get("kind") == "console" and actor.get("id"):
        actor["id"] = "tab-" + hashlib.sha256(actor["id"].encode()).hexdigest()[:16]
    return actor


def observed_state(record):
    # A browser's per-tab header is used together with its server-side lease.
    # Display the same pseudonym as the timeline, never distribute that header.
    state = _public(record)
    for key in ("controller", "last_input_source"):
        value = state.get(key)
        if isinstance(value, str) and value.startswith("developer:"):
            actor = public_actor({"kind": "console", "id": value.removeprefix("developer:")})
            state[key] = "developer:" + actor["id"]
    for key in ("created_by", "controller_source"):
        if state.get(key):
            state[key] = public_actor(state[key])
    return state


class SessionCollaboration:
    def __init__(self, manager):
        self.manager = manager
        self.db = manager.store.db
        # A persisted plain hash of a keystroke could be reversed by enumeration.
        # No live terminal survives restart, so this MAC key need not be stored.
        self.input_key = secrets.token_bytes(32)
        with self.db:
            self.db.execute("""CREATE TABLE IF NOT EXISTS terminal_events (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, data TEXT NOT NULL)""")
            self.db.execute("""CREATE INDEX IF NOT EXISTS terminal_events_by_session
                ON terminal_events(session_id,sequence)""")
            self.db.execute("""CREATE TABLE IF NOT EXISTS terminal_input_receipts (
                session_id TEXT NOT NULL, request_id TEXT NOT NULL, mac BLOB NOT NULL, data TEXT NOT NULL,
                PRIMARY KEY(session_id,request_id))""")

    def event(self, session, kind, **fields):
        # Expirations can be recorded during an overview refresh, which must
        # never touch terminal log files. The pump keeps the durable byte end.
        if session.output_end is not None:
            fields.setdefault("cursor", session.output_end)
        data = {"kind": kind, "actor": public_actor(session.controller_source), "at": time.time(), **fields}
        with self.db:
            self.db.execute("INSERT INTO terminal_events(session_id,data) VALUES (?,?)", (session.id, json.dumps(data)))
            if kind == "input" and fields.get("mode") == "direct" and fields.get("request_id") and fields["outcome"] == "input_sent":
                # The timeline and original browser receipt must agree, even
                # if the manager exits between confirming delivery and reply.
                self.db.execute("""UPDATE terminal_input_receipts
                    SET data=json_set(data,'$.outcome','input_sent','$.written',json('true'),'$.next_offset',?)
                    WHERE session_id=? AND request_id=?""", (fields["next_offset"], session.id, fields["request_id"]))
        session.changed.set()

    def events(self, id, after):
        rows = self.db.execute("""SELECT sequence,data FROM terminal_events
            WHERE session_id=? AND sequence>? ORDER BY sequence LIMIT 100""", (id, after))
        events = [{"sequence": sequence, **json.loads(data)} for sequence, data in rows]
        self.add_command_evidence(id, events)
        return events

    @staticmethod
    def shell_receipt(record):
        state = record.get("state")
        exit_code = record.get("exit_code")
        completed = (
            state in {"succeeded", "failed"} and record.get("outcome") == "shell_command_completed"
            and type(exit_code) is int and 0 <= exit_code <= 255
        )
        if not completed:
            return {"id": record["id"], "state": "running" if state == "running" else "unknown",
                    "exit_code": None, "output_range": None}
        output = record.get("output_range") or {}
        start, end = output.get("start"), output.get("end")
        valid_range = type(start) is int and type(end) is int and 0 <= start <= end <= 2**53 - 1
        return {
            "id": record["id"], "state": "succeeded" if exit_code == 0 else "failed", "exit_code": exit_code,
            "output_range": {"start": start, "end": end} if valid_range else None,
        }

    def update_shell_receipt(self, session, operation_id, **fields):
        """Commit a changed receipt and its observation cursor in one transaction."""
        before = self.manager.store.get(operation_id)
        with self.db:
            record = self.manager.store.write_record({**before, **fields})
            changed = (
                record["kind"] == "session_exec" and type(record.get("cursor")) is int
                and self.shell_receipt(before) != self.shell_receipt(record)
            )
            if changed:
                event = {"kind": "command_update", "mode": "shell", "request_id": record["request_id"],
                         "cursor": record["cursor"], "actor": public_actor(record.get("created_by")), "at": time.time()}
                self.db.execute("INSERT INTO terminal_events(session_id,data) VALUES (?,?)",
                                (session.id, json.dumps(event)))
        if changed:
            session.changed.set()
        return record

    def add_command_evidence(self, id, events):
        # Older shell input events without request IDs cannot be linked to a receipt.
        linked = []
        for event in events:
            mode = event.get("mode")
            if mode not in {"step", "shell"} or type(event.get("cursor")) is not int or not event.get("request_id"):
                continue
            if event["kind"] == "input":
                if event["actor"].get("kind") not in {"agent", "cli"}:
                    continue
            elif event["kind"] != "command_update" or mode != "shell":
                continue
            try:
                key_for = self.manager.step_record_id if mode == "step" else self.manager.shell_commands.record_id
                key = key_for(id, event["request_id"])
            except RemoteError:
                # An invalid historical locator cannot identify an original command.
                continue
            linked.append((key, event))
        if not linked:
            return
        # Resolve only this page's records using the primary-key index. Reading
        # the latest receipt also recovers the current state for archived input
        # events created before live command updates were recorded.
        keys = list(dict.fromkeys(key for key, _ in linked))
        rows = self.db.execute("""SELECT id,data
            FROM records WHERE id IN (SELECT value FROM json_each(?))
              AND json_extract(data,'$.session_id')=? AND kind IN ('session_step','session_exec')""",
            (json.dumps(keys), id))
        receipts = {key: json.loads(data) for key, data in rows}
        for key, event in linked:
            record = receipts.get(key)
            mode = event["mode"]
            expected_kind = "session_step" if mode == "step" else "session_exec"
            if (not record or record["kind"] != expected_kind or record.get("request_id") != event["request_id"]
                    or record.get("cursor") != event["cursor"]):
                continue
            if mode == "shell":
                event["command_receipt"] = self.shell_receipt(record)
            if event["kind"] != "input":
                continue
            if record.get("sensitive") is True or "byte_length" not in event:
                event.pop("byte_length", None)
                event["command_hidden"] = True
            elif record.get("sensitive") is False and not event.get("command_hidden"):
                value = record.get("input" if mode == "step" else "command")
                if isinstance(value, str):
                    event.update(command_preview(value))
                    if mode == "shell" and len(value) <= COMMAND_PREVIEW_LIMIT and all(
                            char.isprintable() or char in "\n\t" for char in value):
                        event["command_text"] = value

    async def observe(self, id, offset=0, after_event=0, wait=0, limit=65536):
        if (type(after_event) is not int or not 0 <= after_event <= 2**53 - 1 or
                type(offset) is not int or not 0 <= offset <= 2**53 - 1 or type(limit) is not int):
            raise RemoteError("invalid_range", "Use nonnegative integer output and event cursors and an integer limit")
        if type(wait) not in (int, float) or not 0 <= wait <= 20:
            raise RemoteError("invalid_timeout", "Observation wait must be 0..20 seconds")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait
        previous_handoff = None
        while True:
            state = observed_state(self.manager.session_get(id))
            output = self.manager.store.read(id, offset=offset, limit=limit)
            output.pop("data_base64")
            events = self.events(id, after_event)
            remaining = deadline - loop.time()
            handoff = state.get("handoff")
            handoff_changed = previous_handoff is not None and handoff != previous_handoff
            if (events or output["data"] or output["gap"] or remaining <= 0 or state["state"] != "open"
                    or id not in self.manager.sessions or self.manager.closing or self.manager.maintenance
                    or handoff_changed):
                return {"session": state, "output": output, "events": events,
                        "next_event": events[-1]["sequence"] if events else after_event}
            session = self.manager.sessions[id]
            previous_handoff = handoff
            if session.control_expires_at is not None:
                remaining = min(remaining, max(0, session.control_expires_at - time.time()))
            session.changed.clear()
            try:
                async with asyncio.timeout(remaining):
                    await session.changed.wait()
            except TimeoutError:
                pass

    def input_receipt(self, id, request_id):
        row = self.db.execute("SELECT data FROM terminal_input_receipts WHERE session_id=? AND request_id=?",
                              (id, request_id)).fetchone()
        if row is None:
            raise RemoteError("not_found", "No direct input receipt with this session and request ID")
        return json.loads(row[0])

    async def direct_input(self, id, token, request_id, data, expected_control_changed_at):
        manager = self.manager
        manager.step_record_id(id, request_id)
        try:
            encoded = data.encode("utf-8") if isinstance(data, str) else b""
        except UnicodeEncodeError:
            encoded = b""
        if not 0 < len(encoded) <= 65536:
            raise RemoteError("invalid_input", "Direct input must contain 1..65536 UTF-8 bytes", {"business_input": "not_sent"})
        if (type(expected_control_changed_at) not in (int, float)
                or not 0 < expected_control_changed_at <= 2**53 - 1):
            raise RemoteError("invalid_params", "Supply the current control_changed_at", {"business_input": "not_sent"})
        session = manager.live_session(id)
        async with session.lock:
            manager.live_session(id)
            session.authorize(token)
            current = manager.session_get(id)
            if manager.maintenance or manager.closing:
                raise RemoteError("update_in_progress", "The manager is ending current sessions", {"business_input": "not_sent"})
            if current["control_changed_at"] != expected_control_changed_at:
                raise RemoteError("control_changed", "Refresh terminal ownership before typing", {"business_input": "not_sent"})
            manager.lifecycle.require(current["target"], current["target_generation"])
            manager.testing.guard_session(id, "write", developer=True)
            scope = f"{id}\0{request_id}\0".encode()
            mac = hmac.digest(self.input_key, scope + encoded, "sha256")
            previous = self.db.execute("SELECT mac,data FROM terminal_input_receipts WHERE session_id=? AND request_id=?",
                                       (id, request_id)).fetchone()
            if previous:
                receipt = json.loads(previous[1])
                if (not hmac.compare_digest(mac, previous[0]) or
                        receipt["control_changed_at"] != expected_control_changed_at):
                    raise RemoteError("request_conflict", "This direct input ID already identifies a different batch",
                                      {"business_input": "not_sent"})
                return receipt
            cursor = manager.store.size(id)
            receipt = {"id": id, "request_id": request_id, "outcome": "unknown", "written": False,
                       "cursor": cursor, "next_offset": cursor, "control_changed_at": expected_control_changed_at,
                       "actor": public_actor(session.controller_source), "at": time.time()}
            with self.db:
                self.db.execute("INSERT INTO terminal_input_receipts VALUES (?,?,?,?)",
                                (id, request_id, mac, json.dumps(receipt)))
            try:
                await manager._session_send(session, data, False, False, mode="direct", request_id=request_id)
            except Exception:
                # Transport errors can occur after a partial write. A GET or
                # duplicate POST returns the durable uncertainty without resending.
                return receipt
            return self.input_receipt(id, request_id)


def next_control_change(previous):
    now = time.time()
    return max(now, math.nextafter(previous, math.inf)) if previous is not None else now

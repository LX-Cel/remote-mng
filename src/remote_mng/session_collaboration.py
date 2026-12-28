"""Read-only terminal observations and durable, content-free direct-input receipts."""
import asyncio
import base64
import hashlib
import hmac
import json
import math
import re
import secrets
import sqlite3
import time

from .errors import RemoteError
from .redact import public_record
from .session_access import check_channel
from .session_identity import request_actor
from .session_readiness import manual_input, reserved
from .session_shell import MAX_COMMAND_BYTES, PROTOCOL
from .terminal_journal import TypingJournal


COMMAND_PREVIEW_LIMIT = 1024
_COMMAND_BEGIN = re.compile(rb"\x1eRMG:([0-9a-f]{32}):BEGIN\x1f")
_COMMAND_BEGIN_SIZE = len(b"\x1eRMG:" + b"0" * 32 + b":BEGIN\x1f")
# A known credential can expand to a visible [REDACTED] while storing a command.
_COMMAND_INLINE_LIMIT = MAX_COMMAND_BYTES * len("[REDACTED]")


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
    state = public_record(record)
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
        self.typing = TypingJournal(manager.store)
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

    def event(self, session, kind, *, db=None, **fields):
        # Expirations can be recorded during an overview refresh, which must
        # never touch terminal log files. The pump keeps the durable byte end.
        if session.output_end is not None:
            fields.setdefault("cursor", session.output_end)
        data = {"kind": kind, "actor": public_actor(session.controller_source), "at": time.time(), **fields}
        # Backpressure can outlast the scheduled sync of the input intent.
        # With no pending sync left, commit the late receipt in full now.
        if db is None or (db is self.typing.writer and session.id not in self.typing.pending):
            db = self.db
        with db:
            db.execute("INSERT INTO terminal_events(session_id,data) VALUES (?,?)", (session.id, json.dumps(data)))
            if kind == "input" and fields.get("mode") == "direct" and fields.get("request_id") and fields["outcome"] == "input_sent":
                # The timeline and original browser receipt must agree, even
                # if the manager exits between confirming delivery and reply.
                db.execute("""UPDATE terminal_input_receipts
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
                    **({"tracking": True} if record.get("tracking") else {}),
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
        if changed or record.get("tracking") != before.get("tracking") or record["state"] != before.get("state"):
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
                actor = event["actor"].get("kind")
                if actor not in {"agent", "cli"} and not (actor == "console" and mode == "shell"):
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
                if id not in self.manager.sessions:
                    event["command_receipt"].pop("tracking", None)
            if event["kind"] != "input":
                continue
            if record.get("sensitive") is True or "byte_length" not in event:
                event.pop("byte_length", None)
                event["command_hidden"] = True
            # The console editor and Agent share the same verified command
            # status. Never turn a human input event into an Agent preview.
            elif event["actor"].get("kind") == "console":
                continue
            elif record.get("sensitive") is False and not event.get("command_hidden"):
                value = record.get("input" if mode == "step" else "command")
                if isinstance(value, str):
                    event.update(command_preview(value))
                    if mode == "shell" and len(value) <= COMMAND_PREVIEW_LIMIT and all(
                            char.isprintable() or char in "\n\t" for char in value):
                        event["command_text"] = value

    def command_frames(self, id, output):
        """Find receipts for complete BEGIN markers ending in this browser page."""
        offset, end = output["offset"], output["next_offset"]
        if end <= offset:
            return []
        data = output["data"].encode("utf-8")
        if len(data) != end - offset:
            # A caller seeking into an old, malformed UTF-8 record can see
            # replacements in the text. Go back to bytes for exact offsets.
            raw = self.manager.store.read(id, offset=offset, limit=end - offset)
            if raw["offset"] != offset or raw["next_offset"] != end:
                return []
            data = base64.b64decode(raw["data_base64"])
        page_start = offset
        prefix_start = max(output["base_offset"], offset - (_COMMAND_BEGIN_SIZE - 1))
        if prefix_start < offset and b"\x1f" in data[:_COMMAND_BEGIN_SIZE - 1]:
            # The page completing a split marker receives its metadata, even
            # if the corresponding event was already consumed.
            prefix = self.manager.store.read(id, offset=prefix_start, limit=offset - prefix_start)
            if prefix["next_offset"] == offset:
                data = base64.b64decode(prefix["data_base64"]) + data
                page_start = prefix["offset"]
        markers = [(page_start + match.start(), match[1].decode("ascii"))
                   for match in _COMMAND_BEGIN.finditer(data) if page_start + match.end() > offset]
        if not markers:
            return []
        nonces = list(dict.fromkeys(nonce for _, nonce in markers))
        rows = self.db.execute("""SELECT data FROM records WHERE kind='session_exec'
            AND json_extract(data,'$.session_id')=?
            AND json_extract(data,'$.nonce') IN (SELECT value FROM json_each(?))""", (id, json.dumps(nonces)))
        receipts = {}
        for raw, in rows:
            record = json.loads(raw)
            nonce = record["nonce"]
            receipts[nonce] = record if nonce not in receipts else None
        frames = []
        for position, nonce in markers:
            record = receipts.get(nonce)
            if not record or record.get("protocol") != PROTOCOL:
                continue
            cursor = record.get("cursor")
            if type(cursor) is not int or not 0 <= cursor <= position:
                continue
            observation = record.get("observation") or {}
            output_range = record.get("output_range") or observation.get("output_range") or {}
            start = output_range.get("start")
            if type(start) is int and start != position + _COMMAND_BEGIN_SIZE:
                continue
            frame = {"offset": position, "nonce": nonce, "id": record["id"], "hidden": record.get("sensitive") is not False}
            if not frame["hidden"]:
                command = record.get("command")
                if not isinstance(command, str) or not command:
                    continue
                frame["command"] = "".join(char if char.isprintable() or char in "\n\t" else ascii(char)[1:-1]
                                           for char in command[:_COMMAND_INLINE_LIMIT])
                if len(command) > _COMMAND_INLINE_LIMIT:
                    frame["command"] += "…"
            frames.append(frame)
            del receipts[nonce]
        return frames

    async def observe(self, id, offset=0, after_event=0, wait=0, limit=65536, *, combine_direct=False):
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
            # The local stream already sends the input receipt separately.
            # Keep its read credit available for the echo, instead of making
            # the browser request another page to see the first output byte.
            # Only metadata waits (at most one frame), never output or errors.
            defer = combine_direct and events and all(
                event["kind"] == "input" and event.get("mode") == "direct"
                and event.get("outcome") == "input_sent" for event in events)
            if defer:
                deadline = min(deadline, loop.time() + .016)
            remaining = deadline - loop.time()
            handoff = state.get("handoff")
            handoff_changed = previous_handoff is not None and handoff != previous_handoff
            if ((events and not defer) or output["data"] or output["gap"] or remaining <= 0 or state["state"] != "open"
                    or state.get("disconnect")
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
            if self.typing.interrupted(id, request_id):
                return {"id": id, "request_id": request_id, "written": False,
                        "outcome": "unknown", "reason": "interrupted"}
            raise RemoteError("not_found", "No direct input receipt with this session and request ID")
        return json.loads(row[0])

    def idle_claimable(self, session, record):
        manager = self.manager
        if (not session or record.get("shared") is not True or record["state"] != "open" or record.get("disconnect")
                or manager.maintenance or manager.closing or session.developer_hold
                or session.controller not in {None, "agent"} or session.id in manager.testing.active):
            return False
        if session.controller == "agent":
            actor = session.controller_source
            if (not session.token or actor.get("kind") != "agent" or not actor.get("id")
                    or manager.shared_terminal.owners.get(session) != actor["id"]):
                return False
        elif session.token:
            return False
        if (record.get("last_input_source") == "agent" and record.get("input_generation")
                and record.get("shell", {}).get("state") != "ready"):
            return False
        if reserved(manager, session, record):
            return False
        return session.input_state.assess(manager, session, record)[0] is None

    def review_release(self, session, epoch, next_agent, confirmation):
        """Return a blocking review or the confirmed handoff risk, never both."""
        manager = self.manager
        if manager.live_session(session.id) is not session or manager.maintenance or manager.closing:
            raise RemoteError("session_disconnected", "Refresh the current terminal before returning control")
        current = manager.session_get(session.id)
        if type(epoch) not in (int, float) or current["control_changed_at"] != epoch:
            raise RemoteError("control_changed", "Refresh terminal ownership before returning control")
        reason, foreground = session.input_state.assess(manager, session, current)
        if not reason and confirmation is None:
            return None, None
        shell = current.get("shell", {})
        handoff = current.get("handoff", {})
        review = {"reason": reason or "uncertain", "foreground": foreground,
                  "pending_input": session.input_state.pending, "waiting": bool(handoff.get("waiting")),
                  "operation_id": shell.get("active_operation"), "shell_state": shell.get("state", "unconfirmed")}
        # Only this manager can mint a confirmation for the exact terminal, input,
        # output, foreground, destination and handoff state the developer saw.
        scope = [session.id, epoch, current.get("input_generation", 0), current["cursor"], shell,
                 current.get("state_label"), session.input_state.output_revision, handoff, next_agent, review]

        def review_code():
            value = json.dumps([session.input_state.review_serial, *scope], sort_keys=True).encode()
            return hmac.digest(self.input_key, value, "sha256").hex()

        if confirmation is not None and hmac.compare_digest(review_code(), confirmation):
            risk = {"review_reason": reason, "foreground": foreground,
                    "pending_input": review["pending_input"]} if reason else None
            return None, risk
        session.input_state.review_serial += 1
        return {**review, "changed": confirmation is not None, "confirmation": review_code()}, None

    async def direct_input(self, id, token, request_id, data, expected_control_changed_at, *,
                           idle_controller=None, expected_input_generation=None, expected_cursor=None, grant=None,
                           live=False, grid=None):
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
        idle = idle_controller is not None
        if grid is not None and (idle or not isinstance(grid, list) or len(grid) != 2 or
                                 not all(type(n) is int and 1 <= n <= 1000 for n in grid)):
            raise RemoteError("invalid_size", "Only a writer can specify a valid terminal grid", {"business_input": "not_sent"})
        if idle and (not manager._validate_controller(idle_controller) or not callable(grant)
                     or not all(type(value) is int and 0 <= value <= 2**53 - 1
                                for value in (expected_input_generation, expected_cursor))
                     or not manual_input(data)):
            raise RemoteError("invalid_input", "Review this terminal before manual input", {"business_input": "not_sent"})
        session = manager.live_session(id)
        async with session.lock:
            if manager.live_session(id) is not session:
                raise RemoteError("session_disconnected", "The original terminal is no longer connected")
            if idle:
                check_channel(id)
            else:
                session.authorize(token)
            current = manager.session_get(id)
            if manager.maintenance or manager.closing:
                raise RemoteError("update_in_progress", "The manager is ending current sessions", {"business_input": "not_sent"})
            scope = f"{id}\0{request_id}\0".encode()
            if idle:
                scope += json.dumps([idle_controller, expected_control_changed_at,
                                     expected_input_generation, expected_cursor]).encode() + b"\0"
            if grid is not None:
                scope = b"\0grid\0" + scope + json.dumps(grid).encode() + b"\0"
            mac = hmac.digest(self.input_key, scope + encoded, "sha256")
            previous = self.db.execute("SELECT mac,data FROM terminal_input_receipts WHERE session_id=? AND request_id=?",
                                       (id, request_id)).fetchone()
            if previous:
                receipt = json.loads(previous[1])
                if (receipt.get("claimed", False) != idle or not hmac.compare_digest(mac, previous[0]) or
                        receipt["control_changed_at"] != current["control_changed_at"] or
                        (not idle and receipt["control_changed_at"] != expected_control_changed_at)):
                    raise RemoteError("request_conflict", "This direct input ID already identifies a different batch",
                                      {"business_input": "not_sent"})
                return receipt
            if current["control_changed_at"] != expected_control_changed_at:
                raise RemoteError("control_changed", "Refresh terminal ownership before typing", {"business_input": "not_sent"})
            manager.lifecycle.require(current["target"], current["target_generation"])
            manager.testing.guard_session(id, "write", developer=not idle)
            # A browser can type while its debounced resize is still in flight.
            # Order window-change and bytes on the same SSH channel, after
            # deduplication and all authority checks, under the same lock.
            if grid is not None:
                if current.get("protocol") != "ssh":
                    raise RemoteError("unsupported", "Only SSH supports resizing", {"business_input": "not_sent"})
                if grid != [current.get("cols"), current.get("rows")]:
                    await manager._resize_locked(session, *grid)
                    manager.live_session(id).authorize(token)
            if idle:
                manager.target_check_binding(current["target"], current["target_generation"],
                                             current["target_config_fingerprint"])
                if (current.get("input_generation", 0) != expected_input_generation
                        or current["cursor"] != expected_cursor or not self.idle_claimable(session, current)):
                    raise RemoteError("foreground_changed", "Review the terminal before taking control",
                                      {"business_input": "not_sent"})
                manager._grant_control(session, idle_controller, request_actor(controller=idle_controller), 30)
                expected_control_changed_at = manager.store.get(id)["control_changed_at"]
                grant(session.token, expected_control_changed_at)
            cursor = manager.store.size(id)
            receipt = {"id": id, "request_id": request_id, "outcome": "unknown", "written": False,
                       "cursor": cursor, "next_offset": cursor, "control_changed_at": expected_control_changed_at,
                       "actor": public_actor(session.controller_source), "at": time.time()}
            if idle:
                receipt["claimed"] = True

            def record_intent(record, db):
                with db:
                    db.execute("INSERT INTO terminal_input_receipts VALUES (?,?,?,?)",
                               (id, request_id, mac, json.dumps(receipt)))
                    manager.store.write_record(record, db=db)
                return db

            def reserve(record):
                db = self.typing.connection(id, expected_control_changed_at, request_id, data) if live and not idle else self.db
                try:
                    return record_intent(record, db)
                except sqlite3.Error:
                    if db is self.db:
                        raise
                    # This is still before terminal.write(). Only retry the local
                    # transaction after a confirmed rollback, never a transport.
                    self.typing.enabled = False
                    if db.in_transaction or self.db.execute(
                            "SELECT 1 FROM terminal_input_receipts WHERE session_id=? AND request_id=?",
                            (id, request_id)).fetchone():
                        raise
                    return record_intent(record, self.db)

            try:
                await manager._session_send(session, data, False, False, mode="direct",
                                            request_id=request_id, reserve=reserve)
            except Exception:
                # A failed preflight didn't write or reserve. A failed transport
                # may have partially written and must keep its durable receipt.
                if not self.db.execute("SELECT 1 FROM terminal_input_receipts WHERE session_id=? AND request_id=?",
                                       (id, request_id)).fetchone():
                    raise
            return self.input_receipt(id, request_id)


def next_control_change(previous):
    now = time.time()
    return max(now, math.nextafter(previous, math.inf)) if previous is not None else now

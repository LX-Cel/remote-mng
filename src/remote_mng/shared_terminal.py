"""Resolve a named device to its working terminal without transferring human control."""
import asyncio
import hashlib
import json
import secrets
import time
from weakref import WeakKeyDictionary, WeakValueDictionary

from .errors import RemoteError
from .session_identity import request_actor
from .transports import terminal_prompt


class SharedTerminal:
    def __init__(self, manager):
        self.manager = manager
        self.owners = WeakKeyDictionary()
        self.locks = WeakValueDictionary()

    @staticmethod
    def actor():
        actor = request_actor()
        if actor["kind"] != "agent" or not actor["id"]:
            raise RemoteError("shared_client_required", "Set --client-id or RMG_CLIENT_ID to a stable ID for this conversation",
                              {"business_input": "not_sent"})
        return actor["id"]

    def locked_target(self, target):
        if not isinstance(target, str) or not target or len(target) > 128:
            raise RemoteError("invalid_target", "Supply a valid device name")
        lock = self.locks.get(target)
        if lock is None:
            lock = self.locks[target] = asyncio.Lock()
        return lock

    def guard_new(self, target, actor):
        """Another shell must not bypass this conversation's human handoff."""
        if actor.get("kind") != "agent" or not actor.get("id"):
            return
        for sid, session in self.manager.sessions.items():
            if not session.developer_hold or self.owners.get(session) != actor["id"]:
                continue
            record = self.manager.store.get(sid)
            if record["target"] == target and record["state"] == "open" and not record.get("disconnect"):
                raise RemoteError("developer_control", "Wait for the developer to return the original terminal",
                                  {"session_id": sid, "business_input": "not_sent"})

    @staticmethod
    def handoff(session):
        value = {**session.handoff, "waiting": bool(session.handoff_waiters)}
        if session.deferred_claim:
            value["after_command"] = session.deferred_claim["operation"]
        if session.handoff_candidates:
            value["requests"] = [code for code, item in session.handoff_candidates.items()
                                 if item["expires"] > time.monotonic()]
        return value

    def offer(self, session, actor):
        """Register interest only. A new conversation never obtains the input lease here."""
        now = time.monotonic()
        candidates = session.handoff_candidates
        for code, item in list(candidates.items()):
            if item["expires"] <= now:
                del candidates[code]
            elif item["actor"] == actor:
                item["expires"] = now + 300
                return code
        if len(candidates) >= 8:
            raise RemoteError("handoff_limit", "Too many pending conversation requests; retry in five minutes",
                              {"session_id": session.id, "business_input": "not_sent"})
        code = secrets.token_hex(4)
        while code in candidates:
            code = secrets.token_hex(4)
        candidates[code] = {"actor": actor, "expires": now + 300}
        session.changed.set()
        return code

    def assign(self, session, code):
        """The console has already checked the browser token and control epoch."""
        candidate = session.handoff_candidates.get(code) if isinstance(code, str) else None
        if not candidate or candidate["expires"] <= time.monotonic():
            raise RemoteError("handoff_expired", "Ask the destination conversation to request this terminal again")
        record = self.manager.session_get(session.id)
        if record.get("shell", {}).get("active_operation"):
            raise RemoteError("shell_command_pending", "Resolve the foreground command before changing conversations")
        self._select(record["target"], record["id"], self.manager.target_check_binding(record["target"]))
        self.owners[session] = candidate["actor"]
        session.handoff_candidates.clear()

    def queue_claim(self, id, controller, epoch, operation, generation, request_id, grant, cancel=None):
        manager = self.manager
        session = manager.live_session(id)
        record = manager.store.get(id)
        if (not manager._validate_controller(controller) or not record.get("shared")
                or type(epoch) not in (float, int) or record.get("control_changed_at") != epoch
                or session.controller != "agent" or session.controller_source.get("kind") != "agent"
                or manager.closing or manager.maintenance):
            raise RemoteError("control_changed", "Refresh the current shared terminal before requesting control")
        shell = record.get("shell", {})
        current = shell.get("active_operation")
        if (not current or current != operation or type(generation) is not int
                or record.get("input_generation") != generation
                or shell.get("state") != "busy" or manager.store.get(current)["kind"] != "session_exec"):
            raise RemoteError("foreground_changed", "Refresh the foreground command before requesting control")
        pending = session.deferred_claim
        if cancel is not None:
            if not pending or (pending["controller"], pending["request_id"]) != (controller, cancel):
                raise RemoteError("control_changed", "This tab no longer has the reviewed request")
            session.deferred_claim = None
            session.changed.set()
            return {"queued": False}
        if pending:
            raise RemoteError("session_busy", "Another takeover is already pending")
        self._select(record["target"], id, manager.target_check_binding(record["target"]))
        manager.testing.guard_session(id, "write", developer=True)
        session.deferred_claim = {"controller": controller, "epoch": epoch, "operation": current,
                                  "generation": generation, "grant": grant, "request_id": request_id}
        session.changed.set()
        return {"queued": True, "request_id": request_id}

    def finish_claim(self, session, result):
        # Called synchronously with the final receipt, before the old agent
        # can queue the next input. No signal or other remote data is sent.
        manager = self.manager
        pending = session.deferred_claim
        session.deferred_claim = None
        session.changed.set()
        current = manager.store.get(session.id)
        if (manager.maintenance or manager.closing or manager.sessions.get(session.id) is not session
                or current["state"] != "open" or current.get("control_changed_at") != pending["epoch"]
                or session.controller != "agent" or result["id"] != pending["operation"]
                or current.get("input_generation") != pending["generation"]):
            return
        try:
            self._select(current["target"], session.id, manager.target_check_binding(current["target"]))
            manager.testing.guard_session(session.id, "write", developer=True)
        except RemoteError:
            return
        controller = pending["controller"]
        manager.testing.handoff(session.id)
        manager._grant_control(session, controller, request_actor(controller=controller), 30)
        pending["grant"](session.token, manager.store.get(session.id)["control_changed_at"])

    def claimed(self, session):
        session.deferred_claim = None
        if session.developer_hold:
            session.handoff = {"state": "held", "returned_at": None, "acknowledged_at": None}
            # Reclaiming an abandoned/expired lease still belongs to the same
            # unreturned human turn. Keep its original input and output cursors.
            if not session.handoff_summary or "from_input" not in session.handoff_summary:
                record = self.manager.store.get(session.id)
                session.handoff_summary = {"from_offset": session.output_end or 0,
                                           "from_input": record.get("input_generation", 0)}
        elif (session.handoff["state"] == "returned" and session.controller_source.get("kind") == "agent"
              and self.owners.get(session) == session.controller_source.get("id")):
            session.handoff["state"] = "resumed"

    def released(self, session, by_developer, resume, changed_at, *, risk=None):
        session.deferred_claim = None
        if by_developer and resume and session.handoff_summary:
            record = self.manager.store.get(session.id)
            data = session.handoff_summary
            session.handoff_summary = {
                "from_offset": data["from_offset"], "to_offset": session.output_end or 0,
                "input_changed": record.get("input_generation", 0) != data.get("from_input"),
                "shell_state": record.get("shell", {}).get("state", "unconfirmed"),
                "pending_operation": record.get("shell", {}).get("active_operation"),
                "needs_review": True,
                **(risk or {}),
            }
        if not resume:
            phase = "held"
        elif by_developer and self.owners.get(session):
            phase = "returned"
        else:
            phase = "idle"
        session.handoff = {"state": phase, "returned_at": changed_at if phase == "returned" else None,
                           "acknowledged_at": None}

    def _wait_status(self, record, session, actor):
        manager = self.manager
        if self.owners.get(session) != actor:
            raise RemoteError("shared_session_busy", "Wait in the Agent conversation that owns this terminal",
                              {"session_id": record["id"], "business_input": "not_sent"})
        if manager.maintenance or manager.closing:
            return "unavailable"
        if record["state"] != "open" or manager.sessions.get(record["id"]) is not session:
            return "disconnected"
        if session.developer_hold or (session.controller or "").startswith("developer:"):
            return "waiting"
        if session.token and session.controller_source.get("id") != actor:
            raise RemoteError("shared_session_busy", "Another controller owns the original terminal",
                              {"session_id": record["id"], "business_input": "not_sent"})
        self._select(record["target"], record["id"], manager.target_check_binding(record["target"]))
        return "ready"

    async def wait_return(self, id, wait=20):
        """Wait for control availability on the caller's exact terminal without sending input."""
        if type(wait) not in (int, float) or not 0 <= wait <= 20:
            raise RemoteError("invalid_timeout", "Handoff wait must be 0..20 seconds")
        actor = self.actor()
        manager = self.manager
        record = manager.session_get(id)
        if record.get("shared") is not True:
            raise RemoteError("invalid_shared_session", "Choose the existing shared terminal",
                              {"session_id": id, "business_input": "not_sent"})
        session = manager.sessions.get(id)
        if session is None:
            return self._wait_result(record, "disconnected")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait
        registered = False
        try:
            while True:
                state = self._wait_status(record, session, actor)
                remaining = deadline - loop.time()
                if state != "waiting" or remaining <= 0:
                    break
                if not registered:
                    registered = True
                    session.handoff_waiters += 1
                    if session.handoff_waiters == 1:
                        session.changed.set()
                if session.control_expires_at is not None:
                    remaining = min(remaining, max(0, session.control_expires_at - time.time()))
                session.changed.clear()
                try:
                    async with asyncio.timeout(remaining):
                        await session.changed.wait()
                except TimeoutError:
                    pass
                record = manager.session_get(id)
        finally:
            if registered:
                session.handoff_waiters -= 1
                if not session.handoff_waiters:
                    session.changed.set()
        if state == "ready" and session.handoff["state"] == "returned" and session.handoff["acknowledged_at"] is None:
            session.handoff["acknowledged_at"] = max(time.time(), session.handoff["returned_at"])
            session.changed.set()
        return self._wait_result(record, state, self.handoff(session))

    @staticmethod
    def _wait_result(record, state, handoff=None):
        return {"session_id": record["id"], "target": record["target"], "state": state,
                "control_changed_at": record.get("control_changed_at"), "handoff": handoff,
                **({"handoff_summary": record["handoff_summary"]} if record.get("handoff_summary") else {})}

    async def ensure(self, target, session_id=None, *, new=False, request_id=None):
        actor = self.actor()
        if type(new) is not bool or (new and (session_id is not None or not request_id)) or (not new and request_id is not None):
            raise RemoteError("invalid_params", "Use --new with a stable request_id and no session selector",
                              {"business_input": "not_sent"})
        async with self.locked_target(target):
            if new:
                manager = self.manager
                binding = manager.target_check_binding(target)
                opened = await manager.session_open(target, shared=True, request_id=request_id,
                    expected_target_generation=binding["target_generation"],
                    expected_target_config_fingerprint=binding["target_config_fingerprint"])
                # A duplicate is a lookup, never a new claim or transfer.
                if not opened.get("duplicate"):
                    self.owners[manager.live_session(opened["id"])] = actor
                return opened
            try:
                return await self._ensure(target, session_id, actor)
            except RemoteError as exc:
                if session_id and exc.code in {"developer_control", "shared_session_busy"}:
                    session = self.manager.live_session(session_id)
                    if self.owners.get(session) != actor:
                        code = self.offer(session, actor)
                        raise RemoteError("handoff_requested",
                            "Ask the developer to choose this code under Terminal details, then retry session shared",
                            {"session_id": session_id, "handoff_code": code, "expires_in_seconds": 300,
                             "business_input": "not_sent"}) from None
                raise

    async def open_developer(self, target, controller, lease_seconds, expected_target_generation,
                             expected_target_config_fingerprint, *, new=False):
        manager = self.manager
        async with self.locked_target(target):
            try:
                binding = manager.target_check_binding(target, expected_target_generation, expected_target_config_fingerprint)
                record = None if new else self._select(target, None, binding)
            except RemoteError as exc:
                raise RemoteError(exc.code, exc.message, {**exc.details, "open_outcome": "not_started"}) from exc
            if record is not None:
                return record
            return await manager.session_open(target, controller=controller, lease_seconds=lease_seconds, shared=True,
                expected_target_generation=binding["target_generation"],
                expected_target_config_fingerprint=binding["target_config_fingerprint"])

    def _select(self, target, session_id, binding, *, actor=None):
        manager = self.manager
        if session_id is not None:
            current = manager.session_get(session_id)
            if current.get("shared") is not True or current["target"] != target:
                raise RemoteError("invalid_shared_session", "Choose an explicitly shared terminal on this device",
                                  {"session_id": session_id, "business_input": "not_sent"})
            candidates = [current]
        else:
            candidates = []
            for live_id in manager.sessions:
                record = manager.store.get(live_id)
                if (record.get("shared") is True and record["target"] == target and record["state"] == "open"
                        and not record.get("disconnect")):
                    candidates.append(manager.session_get(live_id))
        if not candidates:
            return None
        current_candidates = [record for record in candidates
                              if all(record.get(key) == value for key, value in binding.items())]
        if not current_candidates:
            raise RemoteError("session_target_changed", "Reopen the shared terminal using the current device configuration",
                              {"session_ids": [record["id"] for record in candidates], "business_input": "not_sent"})
        if len(current_candidates) > 1:
            # A human opening another tab must not redirect an Agent's work.
            # A single prior binding to this exact conversation is unambiguous.
            if actor:
                owned = [record for record in current_candidates
                         if self.owners.get(manager.sessions[record["id"]]) == actor]
                if len(owned) == 1:
                    return owned[0]
            raise RemoteError("shared_session_ambiguous", "Choose a shared terminal from session_ids and pass its ID with --session",
                              {"session_ids": [record["id"] for record in current_candidates], "business_input": "not_sent"})
        return current_candidates[0]

    async def _ensure(self, target, session_id, actor):
        manager = self.manager
        binding = manager.target_check_binding(target)
        record = self._select(target, session_id, binding, actor=actor)
        if record is None:
            record = await manager.session_open(target, shared=True,
                expected_target_generation=binding["target_generation"],
                expected_target_config_fingerprint=binding["target_config_fingerprint"])
            self.owners[manager.live_session(record["id"])] = actor
            return record
        id = record["id"]
        session = manager.live_session(id)
        if session.developer_hold or (session.controller or "").startswith("developer:"):
            raise RemoteError("developer_control", "Use Return to Agent in the shared terminal, then continue on this same connection",
                              {"session_id": id, "business_input": "not_sent"})
        owner = self.owners.get(session)
        if owner not in (None, actor) or (session.token and (
                owner != actor or session.controller_source.get("id") != actor)):
            raise RemoteError("shared_session_busy", "Continue in the owning conversation or request a handoff with session shared TARGET --session SESSION_ID",
                              {"session_id": id, "business_input": "not_sent"})
        if not session.token:
            record = await manager.session_claim(id)
        self.owners[session] = actor
        return {**record, "control_token": session.token}

    def request_key(self, target, request_id, actor):
        self.manager.step_record_id("shared_terminal", request_id)
        fields = json.dumps([target, request_id, actor], ensure_ascii=False)
        return hashlib.sha256(f"shared_terminal_command\0{fields}".encode()).hexdigest()

    def _stored(self, id):
        try:
            return self.manager.store.get(id)
        except RemoteError as exc:
            if exc.code != "not_found":
                raise
            return None

    def get(self, target, request_id):
        key = self.request_key(target, request_id, self.actor())
        request = self._stored(key)
        if request is None:
            raise RemoteError("not_found", "No shared terminal command receipt exists yet for this device and request ID",
                              {"target": target, "request_id": request_id})
        result = self._stored(request["operation_id"])
        if result is None:
            return {"id": request["operation_id"], "target": target, "session_id": request["session_id"],
                    "request_id": request_id, "state": "unknown", "outcome": "unknown",
                    "reason": "command_receipt_unavailable"}
        if result.get("tracking") and request["session_id"] not in self.manager.sessions:
            return {**result, "tracking": False, "reason": "local_observation_stopped"}
        return result

    async def get_wait(self, target, request_id, wait=0):
        if type(wait) not in (int, float) or not 0 <= wait <= 20:
            raise RemoteError("invalid_timeout", "Shared command receipt wait must be 0..20 seconds")
        receipt = self.get(target, request_id)
        return await self.manager.shell_commands.wait_receipt(receipt, wait)

    async def run(self, target, command, request_id, session_id=None, confirm_posix=False, timeout=30, sensitive=False):
        manager = self.manager
        actor = self.actor()
        manager.shell_commands.validate_timeout(timeout)
        manager.shell_commands.validate_command(command)
        if type(sensitive) is not bool or type(confirm_posix) is not bool:
            raise RemoteError("invalid_params", "Use boolean options for sensitive and confirm_posix")
        fingerprint = hashlib.sha256(json.dumps([command, sensitive], ensure_ascii=False).encode()).hexdigest()
        key = self.request_key(target, request_id, actor)
        async with self.locked_target(target):
            previous = self._stored(key)
            if previous:
                manager.lifecycle.require(target, previous.get("target_generation"))
                id = previous["session_id"]
                if previous["fingerprint"] != fingerprint or session_id not in (None, id):
                    raise RemoteError("request_conflict", "This request ID already belongs to a different shared command or terminal",
                                      {"session_id": id, "request_id": request_id})
                result = self._stored(previous["operation_id"])
                if result is None:
                    return self.get(target, request_id)
                if result["state"] not in {"running", "pending", "unknown"}:
                    return result
                current = manager.session_get(id)
                if current["state"] != "open" or current["control_state"] in {"developer_hold", "expired"} or (
                        current.get("controller") or "").startswith("developer:"):
                    return self.get(target, request_id)
                session_id = id
            terminal = await self._ensure(target, session_id, actor)
            id, token = terminal["id"], terminal["control_token"]
            if not previous:
                await self._prepare(terminal, confirm_posix)
                # The outer receipt is scoped to an Agent, but lower-level
                # shell IDs are unique across the entire terminal. A successor
                # may reuse e.g. "build-1". Do not link it to a prior owner.
                operation_id = manager.shell_commands.record_id(id, request_id)
                if self._stored(operation_id) is not None:
                    raise RemoteError("request_conflict", "This terminal already has a command with that ID",
                                      {"session_id": id, "request_id": request_id, "business_input": "not_sent"})
                manager.store.put({"id": key, "kind": "shared_terminal_command", "target": target,
                                   "session_id": id, "operation_id": operation_id,
                                   "fingerprint": fingerprint, "request_id": request_id})
        return await manager.session_exec(id, command, token, request_id, timeout=timeout, sensitive=sensitive)

    async def _prepare(self, terminal, confirm_posix):
        id, token = terminal["id"], terminal["control_token"]
        manager = self.manager
        shell = terminal.get("shell", {})
        if shell.get("active_operation"):
            raise RemoteError("shell_command_pending", "Read or interrupt the existing command before starting another",
                              {"session_id": id, "operation_id": shell["active_operation"], "business_input": "not_sent"})
        session = manager.live_session(id)
        refresh = session.input_state.check_handoff(manager, session, terminal, confirmed=confirm_posix)
        if not refresh and shell.get("state") == "ready":
            return
        automatic = not confirm_posix
        if automatic and not terminal.get("input_generation"):
            confirm_posix = await self._initial_shell_prompt(id, token)
        if not confirm_posix:
            raise RemoteError("shell_confirmation_required", "Observe this same terminal; once at a POSIX prompt, retry with --confirm-posix",
                              {"session_id": id, "business_input": "not_sent"})
        result = await manager.session_shell_enable(id, token, confirm_posix=True, automatic=automatic)
        if result["shell"]["state"] != "ready":
            raise RemoteError("shell_not_ready", "The current terminal did not confirm a POSIX Shell; check its output before continuing",
                              {"session_id": id, "shell": result["shell"], "business_input": "not_sent"})

    async def _initial_shell_prompt(self, id, token):
        manager = self.manager
        deadline = asyncio.get_running_loop().time() + 3
        while True:
            manager.live_session(id).authorize(token)
            record = manager.session_get(id)
            if record.get("input_generation"):
                return False
            chunk = manager.session_read(id, offset=max(0, record["cursor"] - 2048), limit=2048)
            prompt = terminal_prompt(chunk["data"])
            if prompt is not None:
                return prompt == "shell_candidate"
            if asyncio.get_running_loop().time() >= deadline:
                return False
            await manager.live_session(id).wait_changed(deadline)

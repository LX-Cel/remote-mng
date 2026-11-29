"""Resolve a named device to its working terminal without transferring human control."""
import asyncio
import hashlib
import json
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

    @staticmethod
    def handoff(session):
        return {**session.handoff, "waiting": bool(session.handoff_waiters)}

    def claimed(self, session):
        if session.developer_hold:
            session.handoff = {"state": "held", "returned_at": None, "acknowledged_at": None}
        elif (session.handoff["state"] == "returned" and session.controller_source.get("kind") == "agent"
              and self.owners.get(session) == session.controller_source.get("id")):
            session.handoff["state"] = "resumed"

    def released(self, session, by_developer, resume, changed_at):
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
                "control_changed_at": record.get("control_changed_at"), "handoff": handoff}

    async def ensure(self, target, session_id=None):
        actor = self.actor()
        async with self.locked_target(target):
            return await self._ensure(target, session_id, actor)

    async def open_developer(self, target, controller, lease_seconds, expected_target_generation,
                             expected_target_config_fingerprint):
        manager = self.manager
        async with self.locked_target(target):
            binding = manager.target_check_binding(target, expected_target_generation, expected_target_config_fingerprint)
            record = self._select(target, None, binding)
            if record is not None:
                return record
            return await manager.session_open(target, controller=controller, lease_seconds=lease_seconds, shared=True,
                expected_target_generation=binding["target_generation"],
                expected_target_config_fingerprint=binding["target_config_fingerprint"])

    def _select(self, target, session_id, binding):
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
                if record.get("shared") is True and record["target"] == target and record["state"] == "open":
                    candidates.append(manager.session_get(live_id))
        if not candidates:
            return None
        current_candidates = [record for record in candidates
                              if all(record.get(key) == value for key, value in binding.items())]
        if not current_candidates:
            raise RemoteError("session_target_changed", "Reopen the shared terminal using the current device configuration",
                              {"session_ids": [record["id"] for record in candidates], "business_input": "not_sent"})
        if len(current_candidates) > 1:
            raise RemoteError("shared_session_ambiguous", "Choose the existing shared terminal in the console and pass its ID with --session",
                              {"session_ids": [record["id"] for record in current_candidates], "business_input": "not_sent"})
        return current_candidates[0]

    async def _ensure(self, target, session_id, actor):
        manager = self.manager
        binding = manager.target_check_binding(target)
        record = self._select(target, session_id, binding)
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
            raise RemoteError("shared_session_busy", "Continue in the owning Agent conversation, or end this terminal in the console before opening another",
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
        return result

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
                manager.store.put({"id": key, "kind": "shared_terminal_command", "target": target,
                                   "session_id": id, "operation_id": manager.shell_commands.record_id(id, request_id),
                                   "fingerprint": fingerprint, "request_id": request_id})
        return await manager.session_exec(id, command, token, request_id, timeout=timeout, sensitive=sensitive)

    async def _prepare(self, terminal, confirm_posix):
        id, token = terminal["id"], terminal["control_token"]
        manager = self.manager
        shell = terminal.get("shell", {})
        if shell.get("state") == "ready":
            return
        if shell.get("active_operation"):
            raise RemoteError("shell_command_pending", "Read or interrupt the existing command before starting another",
                              {"session_id": id, "operation_id": shell["active_operation"], "business_input": "not_sent"})
        if not confirm_posix and not terminal.get("input_generation"):
            confirm_posix = await self._initial_shell_prompt(id, token)
        if not confirm_posix:
            raise RemoteError("shell_confirmation_required", "Observe this same terminal; once at a POSIX prompt, retry with --confirm-posix",
                              {"session_id": id, "business_input": "not_sent"})
        result = await manager.session_shell_enable(id, token, confirm_posix=True)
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
            await asyncio.sleep(0.05)

"""Prepare named tools in a single attested interactive shell.

The durable frame is committed before sending input. A timeout can observe that
exact frame again, including the profile load, but never sends it a second time.
"""
from __future__ import annotations

import asyncio
import hashlib
import re
import secrets
import shlex
import time
from typing import NamedTuple

from .errors import RemoteError
from .session_identity import request_actor
from .session_shell import frame_command

_TOOL_PROBES = {"mdbctl": "mdbctl help", "ipmitool": "ipmitool -V"}
_PROFILE = "/etc/profile"


class _Observer(NamedTuple):
    task: asyncio.Task
    session_id: str
    result: asyncio.Future


def _probe_command(tool, marker):
    return (
        f"if command -v {tool} >/dev/null 2>&1; then "
        f"if command alias {tool} >/dev/null 2>&1; then "
        f"command printf '{marker}:alias\\n'; else command printf '{marker}:command\\n'; fi; "
        f"{_TOOL_PROBES[tool]}; else command printf '{marker}:unresolved\\n'; false; fi"
    )


def _tool_result(tool, marker, observed):
    lines = [line.strip() for line in observed["data"].splitlines()]
    resolution = next((line.removeprefix(marker + ":") for line in lines
                       if line in {marker + ":alias", marker + ":command", marker + ":unresolved"}), None)
    if observed.get("truncated") or resolution is None:
        return resolution, "unverified", "incomplete_probe_output"
    if resolution == "unresolved":
        return resolution, "not_checked", "not_resolved"
    if observed["exit_code"] != 0 or any(re.match(r"(?:failed|error)\b", line, re.I) or
                                         "d-bus error" in line.lower() for line in lines):
        return resolution, "failed", "startup_failed"
    if tool == "mdbctl":
        usages = {match[1].lower() for line in lines
                  if (match := re.match(r"usage:\s+(\w+)(?:\s|$)", line, re.I))}
        recognized = {"help", "lsmc"} <= usages
    else:
        recognized = any(re.fullmatch(r"ipmitool version [0-9]+(?:\.[0-9]+)+[\w.+~-]*", line, re.I)
                         for line in lines)
    return (resolution, "verified", None) if recognized else (resolution, "unverified", "unrecognized_output")


class SessionPreparation:
    def __init__(self, manager):
        self.manager = manager
        self.observers = {}

    def record_id(self, sid, rid):
        self.manager.step_record_id(sid, rid)
        return hashlib.sha256(f"session_prepare\0{sid}\0{rid}".encode()).hexdigest()

    def get(self, sid, rid):
        record = self.manager.store.get(self.record_id(sid, rid))
        session = self.manager.session_get(sid)
        shell = session.get("shell", {})
        bound = (session["state"] == "open" and session["controlled"]
                 and record.get("input_generation") == session.get("input_generation", 0)
                 and record.get("control_changed_at") == session.get("control_changed_at"))
        if bound:
            try:
                bound = self.manager.shell_commands.environment_binding(session) == record["binding"]
            except RemoteError:
                bound = False
        current = (bound and record["phase"] == "completed" and shell.get("state") == "ready"
                   and record["state"] in {"succeeded", "partial", "failed"})
        result = {key: value for key, value in record.items() if key != "frame"}
        result.update(current=current, shell_state=shell.get("state", "unconfirmed") if session["state"] == "open" else "lost")
        if record["state"] == "unknown" and record["profile_load"] == "pending":
            result["profile_load"] = "unknown"
        if (bound and record.get("reason") == "observation_timeout" and record.get("frame")
                and shell.get("state") == "busy" and shell.get("active_operation") == record["id"]):
            result["resume_action"] = {"method": "session.prepare", "params": {
                "id": sid, "tools": sorted(record["tools"]), "request_id": rid}}
        for name, tool in result["tools"].items():
            if current and tool["startup"] == "verified":
                tool["next_action"] = {"method": "session.exec", "params": {
                    "id": sid, "prepared_request_id": rid, "prepared_tool": name}}
        return result

    def require_current(self, sid, rid, tool):
        try:
            result = self.get(sid, rid)
        except RemoteError as exc:
            if exc.code != "not_found":
                raise
            result = {}
        if not result.get("current") or result["tools"].get(tool, {}).get("startup") != "verified":
            raise RemoteError("tool_preparation_required", "Prepare this tool in the current session before executing",
                              {"session_id": sid, "tool": tool, "business_input": "not_sent"})

    async def stop_observer(self, sid, token):
        for observer in list(self.observers.values()):
            if observer.session_id == sid and not observer.task.done():
                self.manager.live_session(sid).authorize(token)
                observer.task.cancel()
                await asyncio.gather(observer.task, return_exceptions=True)

    async def prepare(self, sid, tools, token, rid, timeout):
        manager = self.manager
        manager.shell_commands.validate_timeout(timeout)
        if (not isinstance(tools, list) or not tools or len(tools) > len(_TOOL_PROBES)
                or any(not isinstance(t, str) or t not in _TOOL_PROBES for t in tools)
                or len(set(tools)) != len(tools)):
            raise RemoteError("invalid_tools", "Choose mdbctl, ipmitool, or both without duplicates")
        tools = sorted(tools)
        op = self.record_id(sid, rid)
        try:
            record = manager.store.get(op)
        except RemoteError as exc:
            if exc.code != "not_found":
                raise
            record = None
        if record:
            if sorted(record["tools"]) != tools:
                raise RemoteError("request_conflict", "This prepare request belongs to a different set of tools")
            if op in self.observers:
                return await asyncio.shield(self.observers[op].result)
            if record.get("reason") != "observation_timeout" or sid not in manager.sessions:
                return self.get(sid, rid)

        session = manager.live_session(sid)
        session.authorize(token)
        original = manager.store.get(sid)
        if record is None:
            binding = manager.shell_commands.environment_binding(original)
            if any(o.session_id == sid and not o.task.done() for o in self.observers.values()):
                raise RemoteError("shell_command_pending", "Observe the existing preparation before new input")
            shell = manager.shell_commands.state(session)
            if shell.get("state") != "ready" or shell.get("active_operation"):
                raise RemoteError("shell_not_ready", "Confirm the original POSIX Shell before preparing tools",
                                  {"business_input": "not_sent", "session_id": sid})
            session.input_state.check_handoff(manager, session, manager.session_get(sid))
            record = manager.store.put({"id": op, "kind": "session_prepare", "session_id": sid, "target": original["target"],
                "created_by": session.redactor.structured(request_actor()),
                "request_id": rid, "binding": binding, "control_changed_at": original.get("control_changed_at"),
                "input_generation": original.get("input_generation", 0),
                "state": "pending", "phase": "queued", "profile_load": "not_needed",
                "tools": {t: {"startup": "not_checked"} for t in tools}})
            manager.store.update(sid, last_prepare_request_id=rid)
        task = manager.launch(self.run(session, record, token, timeout))
        manager.control_observers[task] = sid
        result = asyncio.get_running_loop().create_future()
        self.observers[op] = _Observer(task, sid, result)

        def finished(done):
            manager.control_observers.pop(done, None)
            self.observers.pop(op, None)
            try:
                if done.cancelled():
                    # Takeover can cancel a worker before its coroutine even starts.
                    # A resumed operation still owns its previously sent frame.
                    saved = manager.store.get(op)
                    if saved["phase"] == "queued" and saved["state"] == "pending" and not saved.get("frame"):
                        manager.store.update(op, state="failed", phase="not_sent", reason="control_changed_before_input")
                    result.set_result(self.get(sid, rid))
                else:
                    result.set_result(done.result())
            except Exception as exc:
                result.set_exception(exc)

        task.add_done_callback(finished)
        return await asyncio.shield(result)

    @staticmethod
    def next_stage(record):
        for tool, result in record["tools"].items():
            if "before" not in result:
                return "before", tool
        if (record["binding"]["profile"] == "hi1712-openubmc" and not record["binding"]["conflict"]
                and record["profile_load"] == "not_needed"
                and any(t["before"] == "unresolved" for t in record["tools"].values())):
            return "load", None
        # Even a nonzero return from a sourced script can change the shell.
        if record["profile_load"] in {"loaded_this_session", "failed"}:
            for tool, result in record["tools"].items():
                if "after" not in result:
                    return "after", tool
        return None, None

    def finish(self, record):
        tools = record["tools"]
        profile = record["profile_load"]
        if profile == "not_needed" and any(t["before"] == "unresolved" for t in tools.values()):
            profile = "not_applicable"
        for result in tools.values():
            result.setdefault("after", result["before"])
            if result["after"] == "unresolved" and profile == "loaded_this_session":
                result["reason"] = "not_found_after_profile"
        count = sum(t["startup"] == "verified" for t in tools.values())
        state = "succeeded" if count == len(tools) else "partial" if count else "failed"
        if profile == "unknown" and not count:
            state = "unknown"
        self.manager.store.update(record["id"], state=state, phase="completed", tools=tools,
                                  profile_load=profile, finished_at=time.time(), frame=None)

    def unconfirmed_load(self, session_record, request_id):
        previous = session_record.get("last_profile_request_id")
        if previous and previous != request_id:
            prior = self.manager.store.get(self.record_id(session_record["id"], previous))
            if prior["profile_load"] in {"pending", "unknown"} and prior.get("frame"):
                return previous
        return None

    async def run(self, session, record, token, timeout):
        manager = self.manager
        shell = manager.shell_commands
        op = record["id"]
        try:
            # The entire preparation is one ordered input operation. The owner
            # can interrupt it; developer takeover cancels this observer first.
            async with session.lock:
                while True:
                    manager.live_session(session.id)
                    session.authorize(token)
                    current = manager.session_get(session.id)
                    if (record["binding"] != shell.environment_binding(current)
                            or record["control_changed_at"] != current.get("control_changed_at")
                            or record["input_generation"] != current.get("input_generation", 0)):
                        raise RemoteError("preparation_context_changed", "Recheck the current session and target")
                    state = shell.state(session)
                    pending = record.get("frame")
                    if pending:
                        if state.get("active_operation") != op:
                            raise RemoteError("preparation_context_changed", "The pending Shell input changed")
                    else:
                        if state.get("state") != "ready" or state.get("active_operation"):
                            raise RemoteError("shell_not_ready", "Confirm the original POSIX Shell before preparing tools")
                        session.input_state.check_handoff(manager, session, current)
                        stage, tool = self.next_stage(record)
                        if stage is None:
                            self.finish(record)
                            break
                        if stage == "load" and (previous := self.unconfirmed_load(current, record["request_id"])):
                            record = manager.store.update(op, profile_load="unknown",
                                previous_profile_request_id=previous, reason="previous_profile_load_unknown")
                            continue
                        record, command = self.begin_frame(session, record, stage, tool, state)
                        pending = record["frame"]
                        await manager._session_send(session, command, True, False, shell_owned=True)
                    observed = await shell.observe(session.id, pending, timeout)
                    reason = observed["reason"]
                    if observed["exit_code"] is None:
                        if reason != "observation_timeout":
                            shell.invalidate(session, reason)
                        self.uncertain(record, reason)
                        break
                    record = self.complete_stage(record, pending, observed)
                    state = shell.finish_frame(session, observed, pending["flags"], pending["terminal_settings"])
                    if state["state"] != "ready":
                        self.uncertain(record, state["reason"])
                        break
        except asyncio.CancelledError:
            self.uncertain(record, "local_observation_stopped")
            if shell.state(session).get("active_operation") == op:
                shell.invalidate(session, "local_observation_stopped")
        except Exception as exc:
            reason = exc.code if isinstance(exc, RemoteError) else "preparation_failed"
            if shell.state(session).get("active_operation") == op:
                shell.invalidate(session, reason)
            self.uncertain(record, reason)
        return self.get(session.id, record["request_id"])

    def begin_frame(self, session, record, stage, tool, state):
        store = self.manager.store
        nonce = secrets.token_hex(16)
        marker = "RMG_TOOL_" + nonce
        if stage == "load":
            path = shlex.quote(_PROFILE)
            command = (f"if [ -r {path} ]; then command printf '{marker}:readable\\n'; "
                       f". {path}; else command printf '{marker}:unreadable\\n'; false; fi")
        else:
            command = _probe_command(tool, marker)
        frame = {"stage": stage, "tool": tool, "nonce": nonce, "cursor": store.size(session.id),
                 "flags": state["flags"], "terminal_settings": state["terminal_settings"]}
        with store.db:
            binding = store.get(session.id)
            if stage == "load":
                binding["last_profile_request_id"] = record["request_id"]
            binding["shell"] = {**state, "state": "busy", "active_operation": record["id"]}
            store.write_record(binding)
            record = store.write_record({**record, "state": "running", "phase": stage, "frame": frame,
                "reason": None, "input_generation": record["input_generation"] + 1,
                "profile_load": "pending" if stage == "load" else record["profile_load"]})
        return record, frame_command(command, nonce)

    def complete_stage(self, record, pending, observed):
        marker = "RMG_TOOL_" + pending["nonce"]
        stage = pending["stage"]
        profile = record["profile_load"]
        if stage == "load":
            if marker + ":unreadable" in observed["data"].splitlines():
                profile = "unreadable"
            elif marker + ":readable" in observed["data"].splitlines():
                profile = "loaded_this_session" if observed["exit_code"] == 0 else "failed"
            else:
                raise RemoteError("incomplete_profile_output", "The profile load could not be confirmed")
        else:
            tool = pending["tool"]
            resolution, startup, reason = _tool_result(tool, marker, observed)
            probe = {"resolution": resolution, "startup": startup, "reason": reason, "exit_code": observed["exit_code"]}
            record["tools"][tool].update({stage: resolution, stage + "_probe": probe, "startup": startup,
                                          "reason": reason, "exit_code": observed["exit_code"]})
        return self.manager.store.update(record["id"], frame=None, state="running", reason=None,
                                         profile_load=profile, tools=record["tools"])

    def uncertain(self, record, reason):
        self.manager.store.update(record["id"], state="unknown", reason=reason,
                                  profile_load="unknown" if record.get("frame", {}) and
                                  record["frame"]["stage"] == "load" else record["profile_load"])

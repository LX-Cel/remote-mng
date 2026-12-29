"""Bounded, durable shutdown of this manager's work before a version switch."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import os
import re
import time

from . import __version__
from .errors import RemoteError
from .update_receipts import write_receipt
from .update_ownership import process_stamp
from .workflows import WORKFLOW_ACTIONS, WorkflowAccess


READ_METHODS = frozenset({
    "extension.list", "extension.show", "extension.get", "extension.history",
    "terminal.blocks", "terminal.output", "terminal.compare", "terminal.context", "terminal.timeline",
    "activity.page", "task.page", "session.list", "session.page", "session.get", "session.read", "session.step.get",
    "session.observe", "session.step.observe", "session.exec.get", "session.prepare.get", "operation.list", "operation.get",
    "session.shared.get", "session.interrupt.get", "session.input.get", "verify.lookup",
    "operation.logs", "operation.request.get", "test.get", "test.list", "test.logs",
    "file.status", "file.history", "file.request.get",
    "target.password.status", "vault.status",
}) | frozenset(f"workflow.{action}" for action, spec in WORKFLOW_ACTIONS.items()
               if spec.access is WorkflowAccess.READ_DURING_UPDATE)
GRACE_SECONDS = 3
CLEANUP_SECONDS = 8


class UpdateShutdown:
    def __init__(self, manager, update_id, stopped):
        self.manager = manager
        self.id = update_id
        self.stopped = stopped
        self.task = None
        self.path = manager.config.home / "updates" / f"shutdown-{update_id}.json"
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.record = {
            "id": update_id, "update_id": update_id, "state": "closing", "version": __version__,
            "manager_pid": os.getpid(), "manager_started": process_stamp(os.getpid()),
            "started_at": time.time(), "sessions": [], "tests": [], "workflows": [],
            "operations": [], "remote_jobs": "query_original_ids",
        }

    @staticmethod
    def validate_id(update_id):
        if not isinstance(update_id, str) or not re.fullmatch(r"[a-f0-9]{32}", update_id):
            raise RemoteError("invalid_update_id", "Expected the update's 32-character identifier")

    def save(self):
        self.record["updated_at"] = time.time()
        write_receipt(self.path, self.record)

    def snapshot(self):
        return deepcopy(self.record)

    def start(self):
        manager = self.manager
        self.record["sessions"] = [
            {"id": sid, "target": manager.store.get(sid)["target"], "state": "pending"}
            for sid in manager.sessions
        ]
        self.record["operations"] = [
            {"id": record["id"], "kind": record["kind"], "state": "pending"}
            for raw, in manager.store.db.execute("""SELECT data FROM records
                WHERE json_extract(data,'$.state') IN ('running','pending')
                AND kind IN ('exec','transfer','session_step','session_exec','workflow_local')""")
            for record in [json.loads(raw)]
        ]
        # Publish intent before stopping schedulers or touching any connection.
        self.save()
        manager.maintenance = manager.closing = True
        for session in manager.sessions.values():
            session.changed.set()
        self.record["tests"] = manager.testing.prepare_update_shutdown(self.id)
        self.record["workflows"] = manager.workflows.prepare_update_shutdown(self.id)
        self.save()
        self.task = asyncio.create_task(self.run())

    async def join(self, tasks, timeout=CLEANUP_SECONDS):
        tasks = {task for task in tasks if task is not asyncio.current_task() and not task.done()}
        if not tasks:
            return 0
        done, pending = await asyncio.wait(tasks, timeout=timeout)
        for task in done:
            if not task.cancelled():
                task.exception()
        return len(pending)

    async def run(self):
        try:
            async with asyncio.timeout(30):
                await self.close_work()
            if self.manager.sessions or self.record.get("pending_observers"):
                raise RemoteError("update_shutdown_cleanup_pending", "Owned resources require manager process cleanup")
            self.record.update(state="completed", finished_at=time.time())
            self.save()
        except Exception as exc:
            self.record.update(state="failed", finished_at=time.time(), error={
                "code": getattr(exc, "code", "update_shutdown_failed"),
                "message": "The manager shutdown needs process cleanup before the version can switch",
            })
            self.save()
        finally:
            self.stopped()

    async def close_work(self):
        manager = self.manager
        pumps = {session.pump for session in manager.sessions.values()}
        tasks = manager.tasks | manager.request_tasks | manager.lifecycle.activity_tasks()
        tasks.difference_update(pumps | manager.connection_cleanups | {self.task})
        for task in tasks:
            if task is not None and not task.done():
                task.cancel()
        pending = await self.join(tasks)
        if pending:
            self.record["pending_observers"] = pending
        self.save()

        # Test cancellation uses the configured, correlated device protocol.
        cancellation = [asyncio.create_task(manager.testing.cancel_for_update(item["id"], self.id,
                                                                            GRACE_SECONDS))
                        for item in self.record["tests"] if item["state"] != "cancelled"]
        if cancellation:
            results = await asyncio.gather(*cancellation, return_exceptions=True)
            for item, result in zip((i for i in self.record["tests"] if i["state"] != "cancelled"), results):
                if isinstance(result, dict):
                    item.update(result)
                else:
                    item.update(state="needs_attention", outcome="unknown")
            self.save()

        exits = [asyncio.create_task(self.close_session(item)) for item in self.record["sessions"]]
        if exits:
            await asyncio.gather(*exits)
        await manager.testing.close()
        await manager.workflows.close()
        for item in self.record["workflows"]:
            item.update(manager.workflows.update_shutdown_status(item["id"]))
        for item in self.record["operations"]:
            current = manager.store.get(item["id"])
            if current.get("state") in {"running", "pending", "unknown"}:
                current = manager.store.update(item["id"], state="unknown", reason="update_shutdown",
                                               update_id=self.id, finished_at=time.time())
            item["state"] = current["state"]

    async def close_session(self, item):
        manager = self.manager
        sid = item["id"]
        session = manager.sessions.get(sid)
        if session is None:
            item.update(state="closed", outcome="already_disconnected")
            self.save()
            return
        now = time.time()
        manager.store.update(sid, reason="update_shutdown", reason_code="update_shutdown", finished_at=now,
                             disconnect={"code": "update_shutdown", "message": "Session ended for a version update",
                                         "at": now, "update_id": self.id})
        try:
            async with asyncio.timeout(GRACE_SECONDS):
                await self.exit_session(session, item)
        except Exception:
            item["exit_outcome"] = "unknown"
        try:
            async with asyncio.timeout(CLEANUP_SECONDS):
                result = await manager.close_session_resources(session, action="update")
            item.update(state="closed", outcome="connection_closed", cleanup=result,
                        remote_process_state="unknown", finished_at=time.time())
        except Exception as exc:
            item.update(state="close_pending", outcome="process_exit_required", error={
                "code": getattr(exc, "code", "connection_close_unconfirmed")})
        self.save()

    async def exit_session(self, session, item):
        manager = self.manager
        record = manager.store.get(session.id)
        # A correlated test cancellation was already attempted. Its application
        # exit is safe only once the protocol confirms returning to the frontend.
        test_id = manager.testing.active.get(session.id)
        if test_id and manager.testing._get(test_id)["state"] not in {"completed", "cancelled"}:
            item["exit_outcome"] = "test_result_unknown"
            return
        command = session.profile.get("exit")
        if command and record.get("state_label") != "outer_prompt_matched":
            item["exit_outcome"] = "exit_intent"
            self.save()
            async with session.lock:
                with manager.testing.internal():
                    result = await manager._session_leave_locked(session, timeout=GRACE_SECONDS)
            item["exit_outcome"] = {
                "outer_prompt_matched": "application_exited", "already_left": "application_exited",
                "input_sent": "exit_sent",
            }.get(result["outcome"], "unknown")
            return
        shell = record.get("shell", {})
        active = shell.get("active_operation")
        if active:
            item["exit_outcome"] = "interrupt_intent"
            self.save()
            operation = manager.store.get(active)
            async with session.lock:
                with manager.testing.internal():
                    await manager._session_send(session, "\x03", False, False, shell_owned=True)
            observed = await manager.shell_commands.observe(session.id, operation, GRACE_SECONDS)
            if observed["exit_code"] is None:
                item["exit_outcome"] = "interrupt_sent"
                return
            shell = manager.shell_commands.finish_frame(session, observed, operation["baseline_flags"],
                                                        operation["baseline_terminal"])
            manager.collaboration.update_shell_receipt(
                session, active, state="succeeded" if observed["exit_code"] == 0 else "failed",
                phase="completed", outcome="shell_command_completed", exit_code=observed["exit_code"],
                observation=observed, output_range=observed["output_range"], finished_at=time.time(),
                reason="update_shutdown", update_id=self.id)
        if shell.get("state") == "ready" or record.get("state_label") == "outer_prompt_matched":
            item["exit_outcome"] = "shell_exit_intent"
            self.save()
            async with session.lock:
                with manager.testing.internal():
                    await manager._session_send(session, "exit", True, False, shell_owned=True)
            item["exit_outcome"] = "shell_exit_sent"
        else:
            item["exit_outcome"] = "connection_close"

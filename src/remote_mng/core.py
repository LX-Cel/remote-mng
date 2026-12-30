"""Shared application interface used by the daemon, CLI and MCP."""
from __future__ import annotations

import asyncio
import sqlite3
import inspect
import base64
import hashlib
import json
import logging
import secrets
import shlex
import time
import uuid
from contextlib import AsyncExitStack
from functools import wraps

import regex

from . import activity
from .config import Config
from .errors import RemoteError, business_input_not_sent, definite_rejection
from .file_transfer import local_transfer_path
from .redact import Redactor, TransferReceiptRedactor, target_secrets
from .rpc_dispatch import call_handler, remember_operation
from .session_collaboration import SessionCollaboration, command_preview, next_control_change
from .session_readiness import InputState
from .start_requests import get_start_request, start_intent
from .session_access import check_channel
from .session_identity import REQUEST_SOURCE, request_actor, session_source
from .store import Store
from .target_lifecycle import TargetLifecycle, checked_binding, track_remote
from .terminal_text import normalize_terminal_text
from . import transports


def session_observer(function):
    @wraps(function)
    async def tracked(self, id, *args, **kwargs):
        task = asyncio.current_task()
        self.session_observers[task] = id
        try:
            return await function(self, id, *args, **kwargs)
        finally:
            self.session_observers.pop(task, None)
    return tracked


class Session:
    def __init__(self, id, terminal, redactor, profile=None):
        self.id = id
        self.terminal = terminal
        self.redactor = redactor
        self.token = "rmg_" + secrets.token_urlsafe(32)
        self.lock = asyncio.Lock()
        self.changed = asyncio.Event()
        self.output_end = None
        self.input_state = InputState()
        self.pump = None
        self.profile = profile or {}
        self.leave_task = None
        self.controller = "agent"
        self.controller_source = session_source()
        self.last_activity_at = time.time()
        self.control_expires_at = None
        self.developer_hold = False
        self.handoff = {"state": "idle", "returned_at": None, "acknowledged_at": None}
        self.handoff_waiters = 0
        self.deferred_claim = None
        self.handoff_candidates = {}
        self.handoff_summary = None
        self.cleanup_stats = {"observers": 0, "console_leases": 0, "console_requests": 0}
        self.runtime_released = False

    def expire_control(self):
        if self.control_expires_at is not None and time.time() >= self.control_expires_at:
            self.token = None
            self.controller = None
            self.control_expires_at = None
            # Losing a browser is not permission for an Agent to resume input.
            self.developer_hold = True
            return True
        return False

    def authorize(self, token):
        check_channel(self.id)
        if self.expire_control():
            raise RemoteError("control_expired", "Developer control expired; explicitly reclaim and hand back the session")
        if not token or not self.token or not secrets.compare_digest(str(token), self.token):
            raise RemoteError("control_required", "Claim this session before writing; a previous owner may have taken control")

    async def wait_changed(self, deadline):
        # All readers inspect state synchronously before entering here. No
        # other task can run between checking the cursor and registering the
        # wait. Event.set wakes *all* registered readers, even after a clear.
        self.changed.clear()
        try:
            async with asyncio.timeout_at(deadline):
                await self.changed.wait()
        except TimeoutError:
            pass


class Manager:
    def __init__(self, home=None):
        self.config = Config(home)
        self.store = Store(self.config.home)
        from . import terminal_evidence
        self.collaboration = SessionCollaboration(self)
        terminal_evidence.initialize(self.store.db)
        self.terminal_evidence = terminal_evidence.TerminalEvidence(self)
        self.sessions: dict[str, Session] = {}
        self._latest_browse: dict[str, object] = {}
        self.tasks = set()
        self.connection_cleanups = set()
        self.closing = False
        self.opening = 0
        self.opening_targets = {}
        self.maintenance = False
        self.active_requests = 0
        self.operation_waiters = {}
        self.request_tasks = set()
        self.update_shutdown = None
        self.closed = False
        self.session_observers = {}
        self.session_cleanup_handlers = []
        from .terminal_views import TerminalViews
        self.terminal_views = TerminalViews()
        from .taskbook import TaskBook
        self.taskbook = TaskBook(self, on_sealed=lambda key, state:
                                  self.extension_event("task.sealed", key, state, task_id=key))
        self.lifecycle = TargetLifecycle(self)
        self.step_tasks = {}
        self.control_observers = {}
        from .session_shell import ShellCommands
        self.shell_commands = ShellCommands(self)
        from .session_prepare import SessionPreparation
        self.session_preparation = SessionPreparation(self)
        from .shared_terminal import SharedTerminal
        self.shared_terminal = SharedTerminal(self)
        from .console_management import ConsoleManagement
        self.console = ConsoleManagement(self)
        from .testing import Testing
        self.testing = Testing(self)
        from .monitoring import DeviceMonitoring
        self.monitoring = DeviceMonitoring(self)
        from .inspection_runs import InspectionRuns
        self.inspections = InspectionRuns(self)
        from .workflows import Workflows
        self.workflows = Workflows(self)
        from .board_verification import BoardVerification
        self.boards = BoardVerification(self)

    @property
    def extensions(self):
        if not hasattr(self, "_extensions"):
            from .extensions.host import ExtensionHost
            self._extensions = ExtensionHost(self)
        return self._extensions

    def extension_event(self, kind, identifier, state, **context):
        from .extensions import revision
        if not (self.maintenance or self.closing) and revision(self.config.home):
            try:
                self.extensions.publish(kind, identifier, state, context)
            except (OSError, RuntimeError, RemoteError, sqlite3.Error):
                # Optional consumers must not interrupt a terminal close or resource release.
                logging.getLogger(__name__).warning("Could not queue extension event %s", kind)

    def launch(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    async def dispatch(self, method, params=None):
        # A read-only browser/agent long poll owns no remote work. In
        # particular it must neither block an update nor prolong shutdown.
        if method == "session.observe":
            return await call_handler(method, self.session_observe, params or {})
        if method == "operation.wait":
            return await call_handler(method, self.operation_wait, params or {})
        if method == "workbench.report":
            from functools import partial
            from .workbench import observe
            return await call_handler(method, partial(observe, self), params or {})
        if method == "session.shared.wait-return":
            return await call_handler(method, self.shared_terminal.wait_return, params or {})
        if method == "session.shared.get":
            return await call_handler(method, self.shared_terminal.get_wait, params or {})
        if self.maintenance:
            from .update_shutdown import READ_METHODS
            reading_groups = method == "console.call" and isinstance(params, dict) and params.get("action") == "device_group.list"
            if method not in READ_METHODS and not reading_groups:
                raise RemoteError("update_in_progress", "The manager is ending current work for an update",
                                  {"update_id": self.update_shutdown.id if self.update_shutdown else None})
        self.active_requests += 1
        task = asyncio.current_task()
        self.request_tasks.add(task)
        try:
            return await self._dispatch(method, params)
        finally:
            self.active_requests -= 1
            self.request_tasks.discard(task)

    def update_readiness(self):
        """Only local ownership matters here; remote durable jobs keep running."""
        blockers = []
        blockers.extend(self.testing.update_blockers())
        blockers.extend(self.workflows.update_blockers())
        if self.sessions or self.opening:
            blockers.append({"code": "active_sessions", "count": len(self.sessions) + self.opening,
                             "ids": sorted(self.sessions)})
        terminal_readers = {session.pump for session in self.sessions.values()}
        background = sum(not task.done() for task in self.tasks if task not in terminal_readers)
        if background or self.active_requests:
            blockers.append({"code": "active_operations", "count": background + self.active_requests})
        result = {"ready": not blockers, "blockers": blockers, "maintenance": self.maintenance,
                  "durable_jobs": "continue_remotely", "remote_checked": False,
                  "automatic_shutdown": True}
        if self.update_shutdown:
            result["shutdown"] = self.update_shutdown.snapshot()
        return result

    def shutdown_for_update(self, update_id, stopped):
        from .update_shutdown import UpdateShutdown
        UpdateShutdown.validate_id(update_id)
        if self.update_shutdown is None:
            self.update_shutdown = UpdateShutdown(self, update_id, stopped)
            self.update_shutdown.start()
        return self.update_shutdown.snapshot()

    def prepare_update(self):
        readiness = self.update_readiness()
        if not readiness["ready"]:
            raise RemoteError("update_blocked", "Finish or explicitly close active local work before updating", readiness)
        self.maintenance = True
        return self.update_readiness()

    async def _dispatch(self, method, params=None):
        if params is not None and not isinstance(params, dict):
            raise RemoteError("invalid_params", "Parameters must be an object")
        if method.startswith("extension."):
            return await self.extensions.call(method[10:], params or {})
        if method.startswith("terminal."):
            return await self.terminal_evidence.call(method.removeprefix("terminal."), params or {})
        if method.startswith("test."):
            return await self.testing.call(method, params or {})
        if method.startswith(("project.", "verify.")):
            return await self.boards.call(method, params or {})
        if method == "workbench.recent":
            from .workbench import recent
            return {"suggestions": await call_handler(method, lambda: recent(self), params or {})}
        if method == "workbench.draft":
            from functools import partial
            from .workbench import draft
            return await call_handler(method, partial(draft, self), params or {})
        if method.startswith("workflow."):
            return await self.workflows.call(method[9:], params or {})
        if method.startswith("file.") and method not in {"file.list", "file.endpoint"}:
            from .native_files import NativeFiles
            return await NativeFiles(self).call(method, params or {})
        if method.startswith(("agent.profile.", "agent.run.")):
            from .agent_runtime import agent_runtime
            return await call_handler(method, agent_runtime(self).call, {"method": method, "params": params or {}})
        if method in {"session.claim", "session.open"} and isinstance(params, dict) and params.get("controller", "agent") != "agent":
            raise RemoteError("developer_control_required", "Developer ownership is only granted by the local console")
        credentials = self.console.credentials
        methods = {
            "monitor.status": self.monitoring.status, "monitor.configure": self.monitoring.configure,
            "monitor.refresh": self.monitoring.refresh, "monitor.events": self.monitoring.events,
            "target.list": self.target_list, "target.put": self.config.put,
            "target.remove": self.target_remove, "target.check": self.target_check,
            "target.inspect": self.target_inspect,
            "target.inspect.start": self.inspections.start, "target.inspect.get": self.inspections.get,
            "target.environment": self.target_environment,
            "target.environment.set": self.target_environment_set,
            "target.snapshot": self.config.snapshot, "target.patch": self.config.patch,
            "target.password.prepare": credentials.prepare, "target.password.set": credentials.set,
            "target.password.status": credentials.status, "vault.status": credentials.vault.status,
            "vault.setup": credentials.setup_vault, "vault.unlock": credentials.unlock_vault,
            "task.create": self.taskbook.create, "task.list": self.taskbook.list, "task.page": self.taskbook.page,
            "task.get": self.taskbook.get, "task.invoke": self.taskbook.invoke,
            "task.seal": self.taskbook.seal, "task.cancel": self.taskbook.cancel, "task.cleanup": self.taskbook.cleanup,
            "profile.list": lambda: self.config.read().get("profiles", {}),
            "exec.start": self.exec_start, "operation.get": self.store.get,
            "operation.request.get": self.operation_request_get,
            "operation.list": self.operation_list, "operation.logs": self.store.read,
            "session.open": self.session_open, "session.list": self.session_list,
            "session.viewed": self.terminal_views.current,
            "session.shared.ensure": self.shared_terminal.ensure, "session.shared.run": self.shared_terminal.run,
            "activity.page": self.activity_page, "session.page": self.session_page,
            "session.get": self.session_get, "session.read": self.session_read,
            "session.input.get": self.collaboration.input_receipt,
            "session.write": self.session_write, "session.wait": self.session_wait,
            "session.claim": self.session_claim, "session.release": self.session_release,
            "session.heartbeat": self.session_heartbeat,
            "session.close": self.session_close, "session.resize": self.session_resize,
            "session.leave": self.session_leave,
            "session.step": self.session_step, "session.step.get": self.session_step_get,
            "session.step.observe": self.session_step_observe,
            "session.shell.enable": self.session_shell_enable,
            "session.exec": self.session_exec, "session.exec.get": self.session_exec_get,
            "session.prepare": self.session_prepare, "session.prepare.get": self.session_prepare_get,
            "session.interrupt": self.session_interrupt, "session.interrupt.get": self.session_interrupt_get,
            "transfer.start": self.transfer_start, "file.list": self.file_list, "file.endpoint": self.file_endpoint,
            "job.install": self.job_install, "job.start": self.job_start,
            "job.status": self.job_status, "job.list": self.job_list,
            "job.logs": self.job_logs, "job.cancel": self.job_cancel,
            "job.health": self.job_health, "job.cleanup": self.job_cleanup,
            "job.storage": self.job_storage, "job.storage.install": self.job_storage_install,
            "console.call": self.console.call,
        }
        if method not in methods:
            raise RemoteError("unknown_method", f"Unknown method: {method}")
        return await call_handler(method, methods[method], params or {})

    def target_list(self, with_identity=False):
        if type(with_identity) is not bool:
            raise RemoteError("invalid_params", "with_identity must be a boolean")
        with self.config.lock:
            settings = self.config.read()
            targets = settings.get("targets", {})
            choices = self.workflows.device_choices(settings) if with_identity else {}
            labels = self.lifecycle.names.labels()
            generations = self.lifecycle.generations_for(targets, reconcile=False) if with_identity or labels else {}
            result = []
            for name, config in targets.items():
                item = {"name": name, "config": config}
                generation = generations.get(name)
                if generation in labels:
                    item["display_name"] = labels[generation]
                if with_identity:
                    item.update(checked_binding(config, generation) if generation else {"binding_state": "unavailable"})
                    item.update(choices[name] if generation else {"workflow_actions": [], "runnable_tests": []})
                result.append(item)
            return result

    def target_environment(self, target):
        from .target_environment import get_environment
        return get_environment(self, target)

    def target_environment_set(self, target, profile, expected_target_generation, expected_target_config_fingerprint):
        from .target_environment import set_environment
        return set_environment(self, target, profile, expected_target_generation, expected_target_config_fingerprint)

    async def target_remove(self, name, dry_run=False, expected_revision=None, plan_id=None,
                            close_sessions=False, acknowledge_unknown=False):
        if any(type(value) is not bool for value in (dry_run, close_sessions, acknowledge_unknown)):
            raise RemoteError("invalid_argument", "Deletion options must be boolean")
        revision = self.config._revision(self.config.read()) if expected_revision is None else expected_revision
        return await self.lifecycle.delete({"name": name, "dry_run": dry_run,
            "expected_revision": revision, "plan_id": plan_id, "close_sessions": close_sessions,
            "acknowledge_unknown": acknowledge_unknown})

    @track_remote("target.inspect")
    async def target_inspect(self, target, directory=None, expected_target_generation=None,
                             expected_target_config_fingerprint=None):
        self.testing.guard_target(target, "target.inspect")
        from .diagnostics import inspect_target
        if expected_target_generation is not None or expected_target_config_fingerprint is not None:
            from .target_environment import declared_profile
            with self.config.lock:
                binding = self.target_check_binding(target, expected_target_generation, expected_target_config_fingerprint)
                profile = declared_profile(self, binding)
            return await inspect_target(self, target, directory, expected_binding=binding, expected_profile=profile)
        return await inspect_target(self, target, directory)

    async def open_check_connection(self, target, cfg, resources, *, need_terminal):
        """Keep the checked endpoint in the caller's exit stack until it can be released."""
        started = time.monotonic()
        terminal = None
        extra = {}
        if cfg["protocol"] == "ssh" and not (need_terminal or cfg.get("login_steps") or cfg.get("login_flow")):
            conn = await resources.enter_async_context(transports.ssh_connection(cfg))
            extra["fingerprint"] = conn.get_server_host_key().get_fingerprint()
            diagnostic = getattr(conn, "_rmg_diagnostic", None)
        else:
            terminal = await transports.open_terminal(cfg)
            resources.push_async_callback(terminal.close)
            if cfg["protocol"] == "ssh":
                extra["fingerprint"] = terminal.conn.get_server_host_key().get_fingerprint()
            diagnostic = getattr(terminal, "diagnostic", getattr(terminal.conn, "_rmg_diagnostic", None))
        result = {"target": target, "connected": True, "protocol": cfg["protocol"], "shell": cfg["shell"],
                  "diagnostic": diagnostic, "helper_installed": "not_checked",
                  "elapsed_ms": round((time.monotonic() - started) * 1000), **extra}
        return result, terminal

    @track_remote("target.check")
    async def target_check(self, target, *, inspect_management=False, expected_target_generation=None,
                           expected_target_config_fingerprint=None):
        self.testing.guard_target(target, "target.check")
        with self.config.lock:
            binding = self.target_check_binding(target, expected_target_generation, expected_target_config_fingerprint)
            cfg = self.connection_target(target, "check", binding, channel="terminal")
        async with AsyncExitStack() as resources:
            result, terminal = await self.open_check_connection(target, cfg, resources, need_terminal=inspect_management)
            if inspect_management:
                from .target_environment import inspect_terminal_entry
                result["management_environment"], result["shell_candidate"] = await inspect_terminal_entry(
                    terminal, cfg["connect_timeout"])
            if not transports.in_diagnostic_scope():
                # The authenticated endpoint is known. Draining a slow peer's
                # close handshake belongs to the manager, not the caller's wait.
                cleanup = self.launch(resources.pop_all().aclose())
                self.connection_cleanups.add(cleanup)
                cleanup.add_done_callback(self._connection_closed)
            return result

    def _connection_closed(self, task):
        self.connection_cleanups.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            logging.getLogger(__name__).warning("Connection cleanup failed (%s)", type(error).__name__)

    def operation_list(self):
        return self.store.operation_records()

    activity_page = activity.activity_page
    device_activity_counts = activity.device_counts

    def operation_request_get(self, request_id):
        return get_start_request(self.store, request_id)

    def new_operation(self, kind, target, *, id=None, **meta):
        id = id or uuid.uuid4().hex
        self.lifecycle.current(target)
        revision = self.config._revision(self.config.read())
        record = self.store.put({"id": id, "kind": kind, "target": target, "state": "running",
                                 "config_revision": revision, "source": REQUEST_SOURCE.get(),
                                 "created_by": request_actor(), **meta})
        remember_operation(record)
        return record

    async def execute_operation(self, record, worker, redactor):
        id = record["id"]
        try:
            result = await worker()
            for stream in ("stdout", "stderr"):
                if stream in result:
                    self.store.append(id, redactor.clean(str(result[stream])), stream)
            summary = redactor.structured({k: v for k, v in result.items() if k not in ("stdout", "stderr")})
            if result.get("outcome") == "unknown" or ("exit_code" in result and result["exit_code"] is None):
                state = "unknown"
            else:
                state = "succeeded" if result.get("exit_code", 0) == 0 else "failed"
            self.store.update(id, state=state, result=summary, finished_at=time.time())
        except asyncio.CancelledError:
            self.store.update(id, state="unknown", reason="local_observation_stopped", finished_at=time.time())
            raise
        except Exception as exc:
            err = redactor.structured(exc.as_dict()) if isinstance(exc, RemoteError) else {
                "code": "execution_error", "message": "Unable to confirm the result; inspect the original operation",
                "details": {"outcome": "unknown", "operation_id": id}}
            uncertain = err["code"] in ("timeout", "connection_lost", "connection_error") or err.get("details", {}).get("outcome") == "unknown"
            if err.get("details", {}).get("diagnostic", {}).get("business_input") == "not_sent":
                uncertain = False
            self.store.update(id, state="unknown" if uncertain else "failed", error=err, finished_at=time.time())
        finally:
            for waiter in self.operation_waiters.pop(id, ()):
                waiter.set()

    async def operation_wait(self, id, wait=20):
        """A disconnected observer cannot cancel, restart or own the underlying operation."""
        if not isinstance(id, str) or type(wait) not in (float, int) or not 0 <= wait <= 20:
            raise RemoteError("invalid_params", "Supply an operation ID and 0..20 second wait")
        record = self.store.get(id)
        if record["kind"] not in {"exec", "transfer"}:
            raise RemoteError("invalid_params", "Only command and transfer receipts support this wait")
        if not wait or record["state"] not in {"running", "pending"}:
            return record
        event = asyncio.Event()
        waiters = self.operation_waiters.setdefault(id, set())
        waiters.add(event)
        try:
            try:
                async with asyncio.timeout(wait):
                    await event.wait()
            except TimeoutError:
                pass
            return self.store.get(id)
        finally:
            waiters.discard(event)
            if not waiters:
                self.operation_waiters.pop(id, None)

    @staticmethod
    def wrap_command(cfg, command, cwd, env):
        if not isinstance(command, str) or not command or "\x00" in command:
            raise RemoteError("invalid_command", "A nonempty command without NUL is required")
        if cwd is not None and not isinstance(cwd, str):
            raise RemoteError("invalid_params", "cwd must be a string", {"business_input": "not_sent"})
        if env is not None and not isinstance(env, dict):
            raise RemoteError("invalid_params", "env must be an object", {"business_input": "not_sent"})
        if cwd or env:
            if cfg.get("shell") not in ("posix", "auto"):
                raise RemoteError("unsupported", "cwd/env wrapping requires shell=posix or auto")
            exports = []
            for name, value in (env or {}).items():
                if not isinstance(name, str) or not regex.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", name):
                    raise RemoteError("invalid_environment", "Invalid environment variable name")
                exports.append(f"export {name}={shlex.quote(str(value))}")
            prefix = ([f"cd {shlex.quote(cwd)}"] if cwd else []) + exports
            return " && ".join(prefix + [f"( {command}\n)"])
        return command

    async def exec_start(self, target, command, cwd=None, env=None, timeout=None, request_id=None):
        intent, previous = start_intent(self, "exec", target, request_id,
                                        [command, cwd, {} if env is None else env, timeout])
        if previous is not None:
            return previous
        self.testing.guard_target(target, "exec.start")
        cfg = self.connection_target(target, "exec")
        if timeout is None:
            timeout = self.config.read().get("settings", {}).get("default_timeout", 30)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 86400:
            raise RemoteError("invalid_timeout", "Timeout must be in (0, 86400] seconds")
        wrapped = self.wrap_command(cfg, command, cwd, env)
        redactor = Redactor(target_secrets(cfg))
        record = self.new_operation("exec", target, command=redactor.clean(command),
                                    requires_environment=bool(env), cwd=redactor.clean(cwd) if cwd else None, **intent)
        self.launch(self.execute_operation(record,
                    lambda: transports.run_command(cfg, wrapped, timeout=timeout), redactor))
        return record

    def file_endpoint(self, target):
        with self.config.lock:
            endpoint = transports.file_endpoint(self.config.target(target))
            binding = self.target_check_binding(target)
            if endpoint.get("available") and (directory := self.lifecycle.last_directory(binding)):
                endpoint["last_directory"] = directory
            return endpoint

    @track_remote("file.list")
    async def file_list(self, target, path=None, inspect_file=False, expected_target_generation=None,
                        expected_target_config_fingerprint=None, remember=False):
        if type(remember) is not bool or remember and inspect_file:
            raise RemoteError("invalid_params", "Only directory listings can remember their location")
        if type(inspect_file) is not bool:
            raise RemoteError("invalid_params", "inspect_file must be a boolean")
        with self.config.lock:
            revision = self.config._revision(self.config.read())
            binding = self.target_check_binding(target, expected_target_generation, expected_target_config_fingerprint)
            cfg = self.connection_target(target, "transfer", binding)
            restore = remember and path is None
            previous = self.lifecycle.last_directory(binding) if restore else None
            if path is None:
                path = (previous or "/tmp") if restore else "/"
        # Concurrent clients may finish reads out of order. Every caller gets its
        # own result, but only the latest navigation can set the shared location.
        generation = binding["target_generation"]
        visit = object()
        if remember:
            self._latest_browse[generation] = visit
        try:
            options = {"inspect_file": True} if inspect_file else {}
            try:
                listing = await transports.list_remote_files(cfg, path, **options)
            except RemoteError as exc:
                # A previous browsing position is a hint. Never redirect an explicit
                # path, inspect a different file or retry authentication on failure.
                if not (restore and path != "/" and exc.code == "not_found"):
                    raise
                with self.config.lock:
                    self.target_check_binding(target, binding["target_generation"], binding["target_config_fingerprint"])
                path = "/"
                listing = await transports.list_remote_files(cfg, path)
                if previous:
                    listing["previous_directory_unavailable"] = True
            if self._latest_browse.get(generation) is visit and listing["path"] != previous:
                self.lifecycle.remember_directory(target, binding, listing["path"])
            return {**listing, "config_revision": revision, **binding}
        except RemoteError as exc:
            redactor = Redactor(target_secrets(cfg))
            error = redactor.structured(exc.as_dict())
            if remember and exc.code in {
                "credential_missing", "authentication_failed", "credential_locked", "vault_locked", "login_required",
                "host_key_untrusted", "host_key_changed", "host_key_mismatch",
            }:
                # Fixing a login or pin can change the binding. Never use a scrubbed
                # string as a path, or advance the cursor for a failed read.
                safe = isinstance(path, str) and redactor.clean(path) == path
                error["details"]["requested_directory"] = path if safe else None
            raise RemoteError(error["code"], error["message"], error["details"]) from None
        finally:
            if self._latest_browse.get(generation) is visit:
                self._latest_browse.pop(generation)

    async def transfer_start(self, target, local_path, remote_path, direction="upload", protocol="sftp", overwrite=False, recursive=False,
                             concurrency=1, conflict=None, resume=False, max_bytes=None, request_id=None,
                             expected_destination_sha256=None, expected_source_sha256=None,
                             expected_target_generation=None, expected_target_config_fingerprint=None):
        parameters = [local_path, remote_path, direction, protocol, overwrite, recursive,
                      concurrency, conflict, resume, max_bytes]
        if expected_destination_sha256 is not None:
            parameters.append(expected_destination_sha256)
        pinned = expected_target_generation is not None or expected_target_config_fingerprint is not None
        if expected_source_sha256 is not None:
            if expected_destination_sha256 is None:
                if not pinned:
                    raise RemoteError("invalid_argument", "核对源文件时还须提供设备代次和配置指纹。")
                parameters.append(None)
            parameters.append(expected_source_sha256)
        if pinned:
            parameters.append({"generation": expected_target_generation, "fingerprint": expected_target_config_fingerprint})
        intent, previous = start_intent(self, "transfer", target, request_id, parameters)
        if previous is not None:
            return previous

        def check_target():
            return self.target_check_binding(target, expected_target_generation, expected_target_config_fingerprint)

        if pinned:
            check_target()
        local_transfer_path(local_path)
        if direction == "upload":
            self.testing.guard_target(target, "transfer.start")
        cfg = self.connection_target(target, "transfer")
        record = self.new_operation("transfer", target, local_path=local_path, remote_path=remote_path,
                                    direction=direction, **intent)

        async def run_transfer():
            # Progress shares the manager's event loop with terminal input.
            # Coalesce intermediate SQLite commits, never the terminal snapshot.
            next_report = 0
            pending = None

            def progress(value):
                nonlocal next_report, pending
                now = time.monotonic()
                single = value.get("total_files", 1) == 1
                if now < next_report and not (single and value.get("phase") in ("verifying", "completed")):
                    pending = value
                    return
                pending = None
                self.store.update(record["id"], progress=value)
                next_report = now + 0.1

            try:
                if pinned:
                    if direction == "upload" and expected_source_sha256 is not None:
                        from .workflow_package import open_project_file

                        def check_source():
                            with open_project_file(local_path, portable=False) as stream:
                                return hashlib.file_digest(stream, "sha256").hexdigest()

                        if await asyncio.to_thread(check_source) != expected_source_sha256:
                            raise RemoteError("source_changed", "源文件与预览不同，请重新核对。", {"business_input": "not_sent"})
                    check_target()
                return await transports.transfer(
                    cfg, local_path, remote_path, direction=direction, protocol=protocol,
                    overwrite=overwrite, recursive=recursive, concurrency=concurrency, conflict=conflict, resume=resume,
                    **({"max_bytes": max_bytes} if max_bytes is not None else {}),
                    **({"expected_destination_sha256": expected_destination_sha256} if expected_destination_sha256 is not None else {}),
                    **({"expected_source_sha256": expected_source_sha256} if expected_source_sha256 is not None else {}),
                    progress=progress)
            finally:
                if pending is not None:
                    self.store.update(record["id"], progress=pending)

        self.launch(self.execute_operation(record, run_transfer, TransferReceiptRedactor(target_secrets(cfg))))
        return record

    @track_remote("session.open", "mutation")
    async def session_open(self, target, command=None, profile=None, controller="agent", lease_seconds=None, request_id=None, source=None,
                           expected_target_generation=None, expected_target_config_fingerprint=None, shared=False,
                           expected_revision=None, unclaimed=False):
        if type(unclaimed) is not bool or (unclaimed and (controller != "agent" or command is not None)):
            raise RemoteError("invalid_params", "An unclaimed terminal cannot run a startup command or grant control")
        if type(shared) is not bool or (shared and (command is not None or profile is not None)):
            raise RemoteError("invalid_params", "Shared terminals open a plain shell without an initial command or profile",
                              {"open_outcome": "not_started"})
        identity = request_actor(source, controller=controller)
        parameters = [command, profile, controller, lease_seconds]
        if expected_revision is not None:
            parameters.append({"expected_revision": expected_revision})
        if expected_target_generation is not None or expected_target_config_fingerprint is not None:
            parameters.extend([expected_target_generation, expected_target_config_fingerprint])
        if shared:
            parameters.append({"shared": True})
        if unclaimed:
            parameters.append({"unclaimed": True})
        intent, previous = start_intent(self, "session", target, request_id, parameters, actor=identity)
        if previous is not None:
            return previous
        try:
            if self.closing or self.maintenance:
                raise RemoteError("update_in_progress", "The manager is ending its sessions for an update")
            self.lifecycle.current(target)
            developer = self._validate_controller(controller)
            self.testing.guard_target(target, "session.open.developer" if developer else "session.open")
            if shared and not developer:
                self.shared_terminal.guard_new(target, identity)
            lease = self._control_lease(30 if lease_seconds is None else lease_seconds) if developer else None
            if not developer and lease_seconds is not None:
                raise RemoteError("invalid_lease", "Only developer sessions use a control lease")
            with self.config.lock:
                opening_binding = self.target_check_binding(target, expected_target_generation,
                                                                expected_target_config_fingerprint)
                cfg = self.connection_target(target, "session", opening_binding)
                opening_revision = self.config._revision(self.config.read())
                if expected_revision is not None and expected_revision != opening_revision:
                    raise RemoteError("config_conflict", "Review the profile again before opening the terminal",
                                      {"revision": opening_revision})
                spec = dict(self.config.profile(profile))
                if spec:
                    spec.setdefault("timeout", self.config.read().get("settings", {}).get("default_timeout", 30))
            if len(self.sessions) + self.opening >= 32:
                raise RemoteError("session_limit", "Close an existing session before opening another (limit 32)")
        except RemoteError as exc:
            raise RemoteError(exc.code, exc.message, {**exc.details, "open_outcome": "not_started"}) from exc
        redactor = Redactor(target_secrets(cfg))
        fields = {"command": redactor.clean(command) if command else None,
                  "state_label": spec.get("name", "unclassified"), "config_revision": opening_revision,
                  "protocol": cfg.get("protocol", "ssh"), "cols": cfg.get("cols", 80), "rows": cfg.get("rows", 24),
                  "created_by": redactor.structured(identity), **opening_binding}
        if shared:
            fields["shared"] = True
        record = self.new_operation("session", target, **fields, **intent) if intent else None
        self.opening += 1
        self.opening_targets[target] = self.opening_targets.get(target, 0) + 1
        terminal = None
        try:
            if self.testing.is_internal():
                terminal = await transports.open_terminal(cfg, command=command, capture_bytes=True)
            else:
                terminal = await transports.open_terminal(cfg, command=command)
            if self.closing or self.maintenance:
                await terminal.close()
                raise RemoteError("update_in_progress", "The manager began updating while the connection opened")
        except BaseException as exc:
            # After the transport returned, an initial command may already have run.
            if terminal is None and isinstance(exc, RemoteError) and business_input_not_sent(exc.as_dict()):
                exc.details["open_outcome"] = "not_started"
            if record:
                error = redactor.structured(exc.as_dict()) if isinstance(exc, RemoteError) else {
                    "code": "connection_lost", "message": "Could not confirm the terminal opening"}
                self.store.update(record["id"], state="failed" if error.get("details", {}).get("open_outcome") == "not_started" else "unknown",
                                  error=error, finished_at=time.time())
                if isinstance(exc, RemoteError):
                    raise RemoteError(error["code"], error["message"],
                                      {**error.get("details", {}), "operation_id": record["id"],
                                       "request_id": request_id, "session_id": record["id"]}) from exc
            raise
        finally:
            self.opening -= 1
            self.opening_targets[target] -= 1
            if not self.opening_targets[target]:
                del self.opening_targets[target]
        if record is None:
            record = self.new_operation("session", target, **fields)
        id = record["id"]
        self.store.update(id, state="open")
        session = Session(id, terminal, redactor, profile=spec)
        session.output_end = self.store.size(id)
        session.controller = controller
        session.controller_source = redactor.structured(identity)
        session.developer_hold = developer
        # Initial profile observation has no browser session ID to heartbeat
        # yet. Reserve enough time, then the HTTP response begins a 30s lease.
        if developer:
            session.control_expires_at = time.time() + lease + spec.get("timeout", 0)
        self.sessions[id] = session
        if getattr(terminal, "byte_encoding", None) and hasattr(terminal, "set_capture"):
            terminal.set_capture(lambda raw, metadata: self.testing.feed_raw(id, raw, metadata))
        self._record_control(session)
        initial = getattr(terminal, "initial_output", "")
        if initial:
            session.input_state.output(initial)
            session.output_end = self.store.append(id, session.redactor.feed(initial))
        session.pump = self.launch(self.pump_session(session))
        # Opening may await a prompt while another window takes over. Never
        # borrow the new owner's token to finish, release or undo this open.
        opening_token = session.token
        result = {**self.store.get(id), "control_token": opening_token, "cursor": self.store.size(id)}
        if shared:
            result["handoff"] = self.shared_terminal.handoff(session)
        try:
            if spec.get("enter"):
                sent = await self._write_session_input(id, spec["enter"], opening_token, newline=True)
                if spec.get("prompt"):
                    observed = await self.session_wait(id, spec["prompt"], offset=sent["cursor"],
                                                       timeout=spec.get("timeout", 15), regex=True)
                    result["profile_observation"] = observed
                    if not observed["matched"] and session.token == opening_token:
                        self.store.update(id, state_label="unknown")
            if unclaimed and session.token == opening_token:
                try:
                    await self.session_release(id, opening_token)
                except RemoteError as exc:
                    if exc.code not in {"control_required", "control_expired"} or session.token == opening_token:
                        raise
            if unclaimed or session.token != opening_token:
                result.pop("control_token", None)
                if shared:
                    result["handoff"] = self.shared_terminal.handoff(session)
            result.update(self.store.get(id))
            result["cursor"] = 0  # caller can read all retained opening output
            return result
        except Exception:
            if session.token == opening_token:
                try:
                    await self.session_close(id, opening_token)
                except RemoteError as exc:
                    if exc.code not in {"control_required", "control_expired"}:
                        raise
            raise

    async def pump_session(self, session):
        try:
            while data := await session.terminal.read(4096):
                session.last_activity_at = time.time()
                session.input_state.output(data)
                clean = session.redactor.feed(data)
                if clean:
                    session.output_end = self.store.append(session.id, clean)
                    self.testing.feed(session.id, clean)
                session.changed.set()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            record = self.store.get(session.id)
            if record["state"] == "open" and not record.get("disconnect"):
                detail = session.redactor.structured(exc.as_dict()) if isinstance(exc, RemoteError) else {
                    "code": "transport_error", "message": "The terminal connection ended unexpectedly"}
                cause = detail.get("details", {})
                self.store.update(session.id, reason=session.redactor.clean(str(exc)), disconnect={
                    "code": detail["code"], "message": detail["message"], "at": time.time(),
                    "input_delivery": "unknown",
                    "error_type": cause.get("error_type", type(exc).__name__), "errno": cause.get("errno", getattr(exc, "errno", None))})
                session.changed.set()
        finally:
            close_error = None
            try:
                await session.terminal.close()
            except Exception as exc:
                close_error = exc
            tail = session.redactor.feed("", final=True)
            if tail:
                session.output_end = self.store.append(session.id, tail)
                self.testing.feed(session.id, tail)
            if self.store.get(session.id)["state"] == "open":
                existing = self.store.get(session.id).get("disconnect")
                self.store.update(session.id, state="disconnected", finished_at=time.time(), last_activity_at=session.last_activity_at, disconnect=existing or {
                    "code": "remote_closed", "message": "The remote terminal closed", "at": time.time()})
                self.collaboration.event(session, "disconnect", outcome=(existing or {}).get("code", "remote_closed"),
                                         actor={"kind": "system", "name": None, "id": None})
            self.shell_commands.invalidate(session, "connection_lost")
            self.testing.disconnected(session.id)
            if close_error is None:
                self.sessions.pop(session.id, None)
                self.release_session_runtime(session)
            else:
                self.store.update(session.id, state="close_failed", close_error={
                    "code": getattr(close_error, "code", "connection_close_unconfirmed"),
                    "message": "Local connection closure needs another attempt"})
            session.changed.set()

    def release_session_runtime(self, session):
        if not session.runtime_released:
            self.collaboration.typing.release(session.id)
            session.token = session.controller = session.control_expires_at = None
            session.developer_hold = False
            session.deferred_claim = None
            session.handoff_candidates.clear()
            self.store.update(session.id, controller=None, controller_source=None,
                              control_state="unavailable", control_expires_at=None)
            for release in self.session_cleanup_handlers:
                counts = release({session.id}) or {}
                for key, count in counts.items():
                    session.cleanup_stats[key] = session.cleanup_stats.get(key, 0) + count
            session.runtime_released = True
        return dict(session.cleanup_stats)

    async def close_session_resources(self, session, action="close", control_token=None):
        """Join owned observers and the actual connection before reporting close."""
        current = asyncio.current_task()
        observers = {task for task, sid in self.session_observers.items() if sid == session.id}
        observers.update(task for task, sid in self.control_observers.items() if sid == session.id)
        observers.update(task for key, task in self.step_tasks.items()
                         if self.store.get(key).get("session_id") == session.id)
        observers.update(task for key, task in self.shell_commands.waiters.items()
                         if self.store.get(key).get("session_id") == session.id)
        if session.leave_task:
            observers.add(session.leave_task)
        observers = {task for task in observers if task is not current and not task.done()}
        for task in observers:
            task.cancel()
        if observers:
            _, pending = await asyncio.wait(observers, timeout=5)
            if pending:
                raise RemoteError("runtime_cleanup_pending", "Local terminal observers have not stopped; retry after they finish",
                                  {"session_id": session.id, "pending_observers": len(pending)})
            await asyncio.gather(*observers, return_exceptions=True)
            session.cleanup_stats["observers"] += len(observers)
        try:
            # Python 3.11 wait_for() schedules lock.acquire() in another task,
            # allowing a later claim to queue first and invalidate this close's
            # token. Keep timeout protection without changing lock ordering.
            async with asyncio.timeout(5):
                await session.lock.acquire()
        except TimeoutError:
            raise RemoteError("runtime_cleanup_pending", "Terminal input is still finishing; retry after it completes",
                              {"session_id": session.id}) from None
        try:
            if control_token is not None:
                session.authorize(control_token)
            self._control_event(session, action)
            fields = {"state": "closing"}
            if not self.store.get(session.id).get("disconnect"):
                fields["disconnect"] = {"code": "user_closed", "message": "The terminal was closed", "at": time.time()}
            self.store.update(session.id, **fields)
            try:
                closed = await session.terminal.close()
            except Exception:
                self.store.update(session.id, state="close_failed")
                self.collaboration.event(session, action, outcome="close_failed")
                raise
            if session.pump and session.pump is not current and not session.pump.done():
                session.pump.cancel()
                await asyncio.gather(session.pump, return_exceptions=True)
            self.sessions.pop(session.id, None)
            self.store.update(session.id, state="closed", finished_at=time.time(), last_activity_at=session.last_activity_at)
            self.collaboration.event(session, action, outcome="closed")
            self.extension_event("session.closed", session.id, "closed", session_id=session.id)
            counts = self.release_session_runtime(session)
            return {"id": session.id, "forced": bool((closed or {}).get("forced")), "runtime_released": counts}
        finally:
            session.lock.release()

    def session_list(self):
        return [{**self._session_view(record), "cursor": self.store.size(record["id"])}
                for record in self.store.list("session")]

    def expire_session_leases(self):
        for session in self.sessions.values():
            if session.expire_control():
                self._record_control(session, "expired")

    def session_page(self, query="", offset=0, limit=25):
        if not isinstance(query, str) or len(query) > 200:
            raise RemoteError("invalid_params", "Session search must contain at most 200 characters")
        if (isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= 2**53 - 1
                or isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100):
            raise RemoteError("invalid_params", "Use a non-negative session offset and a limit between 1 and 100")
        self.expire_session_leases()
        page = self.store.session_page(self.sessions, query=query.strip(), offset=offset, limit=limit,
                                       matching_generations=self.lifecycle.names.matching_generations(query.strip()))
        for key in ("active", "history"):
            page[key] = [self._session_view(record) for record in page[key]]
        return page

    def session_summaries(self, limit):
        records = self.store.list("session", limit=limit)
        # Hidden live sessions still have the same lease-expiry semantics as a full list.
        visible = {r["id"] for r in records}
        for id, session in self.sessions.items():
            if id not in visible and session.expire_control():
                self._record_control(session, "expired")
        return [self._session_view(record) for record in records]

    def session_get(self, id):
        record = self.store.get(id)
        if record["kind"] != "session":
            raise RemoteError("not_a_session", "This ID does not identify a session")
        return {**self._session_view(record), "cursor": self.store.size(id)}

    def _session_view(self, record):
        session = self.sessions.get(record["id"])
        if session:
            if session.expire_control() or (session.developer_hold and not session.token and record.get("control_state") == "owned"):
                self._record_control(session, "expired")
                record = self.store.get(record["id"])
            record["last_activity_at"] = session.last_activity_at
            if record.get("shared") and record["state"] == "open":
                record["handoff"] = self.shared_terminal.handoff(session)
                record["has_agent"] = self.shared_terminal.owners.get(session) is not None
                if session.handoff_summary:
                    record["handoff_summary"] = session.handoff_summary.copy()
        else:
            record.update(controller=None, controller_source=None, control_state="unavailable", control_expires_at=None)
        if title := self.lifecycle.names.labels().get(record.get("target_generation")):
            record["target_display_name"] = title
        return {**record, "controlled": bool(session and session.token),
                "profile": session.redactor.structured(session.profile) if session else record.get("profile", {})}

    def live_session(self, id):
        session = self.sessions.get(id)
        if not session or (record := self.store.get(id))["state"] != "open" or record.get("disconnect"):
            raise RemoteError("session_disconnected", "The original terminal is no longer connected; open a new session")
        self.lifecycle.current(record["target"])
        if session.expire_control():
            self._record_control(session, "expired")
        return session

    def session_read(self, id, offset=0, limit=65536):
        self.session_get(id)
        return self.store.read(id, offset=offset, limit=limit)

    async def session_observe(self, id, offset=0, after_event=0, wait=0, limit=65536):
        return await self.collaboration.observe(id, offset, after_event, wait, limit)

    async def session_write(self, id, data, control_token, newline=False, sensitive=False, raw=False, request_id=None):
        if request_id is not None:
            if raw is not False:
                raise RemoteError("invalid_params", "Raw terminal keys cannot be recorded as an interactive step")
            return await self._recorded_input(id, data, control_token, request_id, None, 0, False, newline, sensitive, False)
        return await self._write_session_input(id, data, control_token, newline, sensitive, raw,
                                               command_line=newline and not raw and not self.testing.is_internal())

    async def _write_session_input(self, id, data, control_token, newline=False, sensitive=False, raw=False,
                                   *, command_line=False):
        session = self.live_session(id)
        self.validate_session_input(data, newline, sensitive)
        if not isinstance(raw, bool):
            raise RemoteError("invalid_params", "raw must be a boolean")
        async with session.lock:
            self.live_session(id)
            session.authorize(control_token)
            before = await self._session_send(session, data, newline, sensitive, mode="direct" if raw else "write",
                                              command_line=command_line)
        return {"id": id, "written": True, "cursor": before, "next_offset": self.store.size(id),
                "outcome": "input_sent"}

    @staticmethod
    def validate_session_input(data, newline, sensitive):
        if not isinstance(data, str) or len(data.encode("utf-8")) > 1048576:
            raise RemoteError("invalid_input", "Session input must be text, at most 1 MiB in UTF-8")
        if not isinstance(newline, bool) or not isinstance(sensitive, bool):
            raise RemoteError("invalid_input", "newline and sensitive must be booleans")

    async def _session_send(self, session, data, newline, sensitive, shell_owned=False, *, mode="write", request_id=None,
                            command_line=False, reserve=None):
        """Send under the session lock; invalidate observations before input."""
        self.testing.guard_session(session.id, "write", developer=session.controller.startswith("developer:")
                                   if isinstance(session.controller, str) else False)
        if not shell_owned:
            self.shell_commands.before_input(session)
        if sensitive:
            session.redactor.add(data)
            if hasattr(session.terminal, "_secrets") and data not in session.terminal._secrets:
                session.terminal._secrets.append(data)
        record = self.store.get(session.id)
        before = self.store.size(session.id)
        session.last_activity_at = time.time()
        record.update(state_label="unknown", input_generation=record.get("input_generation", 0) + 1,
                      last_input_cursor=before, last_input_source=session.controller,
                      last_activity_at=session.last_activity_at)
        # Commit the delivery intent and generation together before transport
        # I/O. Never keep a database transaction open across an await.
        if reserve:
            db = reserve(record)
        else:
            self.store.put(record)
            db = self.store.db
        # The existing draft/sensitive input audit contract remains intact.
        # Raw keystrokes can contain invisible input and must never enter it.
        if mode != "direct":
            self._control_event(session, "input", input="[REDACTED]" if sensitive else session.redactor.clean(data),
                                sensitive=sensitive, newline=newline, cursor=before)
        wire_data = data + ("\n" if newline else "")
        fields = {"mode": "shell" if shell_owned else mode, "cursor": before}
        if not (session.controller or "").startswith("developer:"):
            caller = request_actor()
            if caller["kind"] in {"agent", "cli"}:
                fields["actor"] = session.redactor.structured(caller)
        actor = fields.get("actor", session.controller_source)
        if sensitive:
            fields["command_hidden"] = True
        else:
            fields["byte_length"] = len(wire_data.encode("utf-8"))
            # Only an explicit, complete session.write line has no structured
            # receipt to consult later. Never reconstruct it from typed keys.
            if (command_line and actor.get("kind") in {"agent", "cli"} and data.strip() and not any(
                    (ord(char) < 32 and char not in "\n\t") or 127 <= ord(char) <= 159 for char in data)):
                fields.update(command_preview(session.redactor.clean(data)))
        if request_id is not None:
            fields["request_id"] = request_id
        with self.lifecycle.activity(record["target"], "session.input", "mutation"):
            try:
                await session.terminal.write(wire_data)
            except (Exception, asyncio.CancelledError):
                session.input_state.uncertain = True
                self.collaboration.event(session, "input", **fields, next_offset=self.store.size(session.id), outcome="unknown")
                raise
        session.input_state.sent(wire_data, framed=shell_owned)
        self.collaboration.event(session, "input", db=db, **fields, next_offset=self.store.size(session.id), outcome="input_sent")
        return before

    async def session_shell_enable(self, id, control_token, confirm_posix=False, timeout=10, *, automatic=False):
        self.testing.guard_session(id, "shell.enable")
        task = self.launch(self.shell_commands.enable(id, control_token, confirm_posix, timeout, automatic=automatic))
        self.control_observers[task] = id
        task.add_done_callback(lambda completed: self.control_observers.pop(completed, None))
        return await asyncio.shield(task)

    async def session_exec(self, id, command, control_token, request_id, timeout=30, sensitive=False,
                           prepared_request_id=None, prepared_tool=None):
        self.testing.guard_session(id, "exec")
        return await self.shell_commands.execute(id, command, control_token, request_id, timeout, sensitive,
                                                 prepared_request_id, prepared_tool)

    def session_exec_get(self, id, request_id):
        return self.shell_commands.get(id, request_id)

    async def session_prepare(self, id, tools, control_token, request_id, timeout=10):
        self.testing.guard_session(id, "exec")
        return await self.session_preparation.prepare(id, tools, control_token, request_id, timeout)

    def session_prepare_get(self, id, request_id):
        return self.session_preparation.get(id, request_id)

    def session_interrupt_get(self, id, request_id):
        self.session_get(id)
        return self.store.get(self.step_record_id(id, request_id, kind="session_interrupt"))["receipt"]

    async def session_interrupt(self, id, control_token, request_id=None):
        if request_id is not None:
            key = self.step_record_id(id, request_id, kind="session_interrupt")
            try:
                return self.session_interrupt_get(id, request_id)
            except RemoteError as exc:
                if exc.code != "not_found":
                    raise
            session = self.live_session(id)
            session.authorize(control_token)
            self.testing.guard_session(id, "write", developer=(session.controller or "").startswith("developer:"))
            # Persist before the first await. Lost responses, including a manager
            # restart, never turn a retry into Ctrl-C for a later foreground app.
            self.store.put({"id": key, "kind": "session_interrupt", "session_id": id,
                            "target": self.store.get(id)["target"], "request_id": request_id,
                            "created_by": session.redactor.structured(request_actor()), "state": "unknown",
                            "receipt": {"id": id, "request_id": request_id, "state": "unknown",
                                        "outcome": "unknown", "remote_process_state": "unknown"}})
        await self.session_preparation.stop_observer(id, control_token)
        receipt = await self.shell_commands.interrupt(id, control_token)
        if request_id is not None:
            receipt = {**receipt, "request_id": request_id}
            self.store.update(key, state="observed", receipt=receipt)
        return receipt

    def _observe_outer_prompt(self, id, window, cursor):
        """Recognize an explicitly configured outer prompt in fresh output.

        This also protects a manual write/observe/leave workflow. Historical
        prompts from before the newest input cannot establish the current phase.
        """
        session = self.sessions.get(id)
        pattern = session.profile.get("exit_prompt") if session else None
        if not pattern or not window:
            return
        try:
            match = regex.search(f"(?:{pattern})\\s*\\Z", window, timeout=0.05)
        except (regex.error, TimeoutError):
            return
        if not match:
            return
        record = self.store.get(id)
        match_start = cursor - len(window.encode("utf-8")) + len(window[:match.start()].encode("utf-8"))
        if match_start >= record.get("last_input_cursor", 0):
            if record.get("state_label") != "outer_prompt_matched" or record.get("phase_cursor") != cursor:
                self.store.update(id, state_label="outer_prompt_matched", phase_cursor=cursor,
                                  phase_observed_at=time.time())

    @staticmethod
    def compile_session_pattern(pattern, timeout, is_regex):
        if not isinstance(pattern, str) or not pattern or len(pattern) > 2048:
            raise RemoteError("invalid_pattern", "Pattern must be 1..2048 characters")
        if not isinstance(timeout, (int, float)) or not 0 <= timeout <= 60:
            raise RemoteError("invalid_timeout", "Observation timeout must be 0..60 seconds; repeat for longer waits")
        if not isinstance(is_regex, bool):
            raise RemoteError("invalid_pattern", "regex must be a boolean")
        import regex as engine
        try:
            return engine.compile(pattern if is_regex else engine.escape(pattern))
        except engine.error as exc:
            raise RemoteError("invalid_pattern", str(exc)) from exc

    @session_observer
    async def session_wait(self, id, pattern, offset=0, timeout=30, regex=False, normalize=False):
        self.session_get(id)
        compiled = self.compile_session_pattern(pattern, timeout, regex)
        if not isinstance(normalize, bool):
            raise RemoteError("invalid_params", "normalize must be a boolean")
        deadline = asyncio.get_running_loop().time() + timeout
        cursor, captured = offset, ""
        discarded = False
        gap = False
        while True:
            chunk = self.session_read(id, offset=cursor, limit=65536)
            cursor = chunk["next_offset"]
            if chunk["gap"]:
                # Never manufacture a match by joining opposite sides of a
                # retention gap. The returned capture has the same guarantee.
                captured = ""
                gap = discarded = True
            # Match across the page boundary before trimming the tail returned
            # to the caller and retained as context for the next page.
            window = captured + chunk["data"]
            captured = window[-65536:]
            discarded = discarded or len(captured) < len(window)
            try:
                candidate = normalize_terminal_text(window) if normalize else window
                match = compiled.search(candidate, timeout=0.05)
            except TimeoutError as exc:
                raise RemoteError("pattern_timeout", "Pattern is too expensive to evaluate") from exc
            if chunk["eof"]:
                self._observe_outer_prompt(id, window, cursor)
            if match:
                return {"id": id, "matched": True, "match": match.group(), "data": captured,
                        "next_offset": cursor, "truncated": discarded, "log_truncated": chunk["log_truncated"],
                        "base_offset": chunk["base_offset"], "gap": gap,
                        "state": chunk["state"], "outcome": "output_matched"}
            if not chunk["eof"]:
                continue
            if chunk["state"] != "open" or asyncio.get_running_loop().time() >= deadline:
                return {"id": id, "matched": False, "data": captured, "next_offset": cursor,
                        "truncated": discarded, "log_truncated": chunk["log_truncated"],
                        "base_offset": chunk["base_offset"], "gap": gap,
                        "state": chunk["state"], "outcome": "unknown"}
            await self.live_session(id).wait_changed(deadline)

    @staticmethod
    def step_record_id(id, request_id, *, kind="session_step"):
        if not isinstance(request_id, str) or not regex.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", request_id):
            raise RemoteError("invalid_request_id", "request_id must be 1..128 ASCII letters, digits, '.', '_', ':' or '-'")
        return hashlib.sha256(f"{kind}\0{id}\0{request_id}".encode()).hexdigest()

    def session_step_get(self, id, request_id):
        self.session_get(id)
        record = self.store.get(self.step_record_id(id, request_id))
        if record["kind"] != "session_step" or record["session_id"] != id:
            raise RemoteError("not_a_session_step", "This record is not a step for the given session")
        return record

    async def session_step_observe(self, id, request_id, timeout=0):
        """Observe the original delivered step without claiming control or repeating input."""
        record = self.session_step_get(id, request_id)
        pattern = record.get("pattern")
        if type(timeout) not in (int, float) or not 0 <= timeout <= 60:
            raise RemoteError("invalid_timeout", "Step observation timeout must be 0..60 seconds")
        if (record["state"] != "unknown" or not record.get("written") or record.get("sensitive")
                or not pattern or not record.get("can_observe_pattern", "[REDACTED]" not in pattern)):
            return record
        generation = record.get("input_generation")
        if generation is None or self.store.get(id).get("input_generation") != generation:
            return {**record, "reason": "subsequent_input"}
        observed = await self.session_wait(id, pattern, offset=record["cursor"], timeout=timeout,
                                           regex=record["regex"], normalize=record.get("normalize", False))
        # The read does not hold the input lock. A human can type while it
        # waits; later input invalidates attribution even if the text matches.
        current = self.session_step_get(id, request_id)
        if current["state"] != "unknown":
            return current
        if self.store.get(id).get("input_generation") != generation:
            return {**current, "reason": "subsequent_input"}
        if observed["matched"]:
            return self.store.update(current["id"], state="succeeded", phase="matched", observation=observed,
                                     next_offset=observed["next_offset"], outcome=observed["outcome"],
                                     reason=None, finished_at=time.time(),
                                     advice="Output matched; check business success criteria")
        return {**current, "observation": observed, "next_offset": observed["next_offset"]}

    async def session_step(self, id, data, control_token, request_id, pattern,
                           timeout=30, regex=False, newline=True, sensitive=False, normalize=False):
        """Persist send intent, then serialize one input and its observation.

        Retries of an existing request only observe; neither a caller's lost
        response nor a restarted manager grants permission to repeat input.
        Matching output is evidence of a pattern, not remote exactly-once work.
        """
        self.compile_session_pattern(pattern, timeout, regex)
        if not isinstance(normalize, bool):
            raise RemoteError("invalid_params", "normalize must be a boolean")
        return await self._recorded_input(id, data, control_token, request_id, pattern, timeout, regex,
                                          newline, sensitive, normalize)

    async def _recorded_input(self, id, data, control_token, request_id, pattern, timeout, regex,
                              newline, sensitive, normalize):
        self.validate_session_input(data, newline, sensitive)
        session_record = self.session_get(id)
        operation_id = self.step_record_id(id, request_id)
        parameters = [data, pattern, regex, newline, sensitive]
        if normalize:
            parameters.append(True)
        fingerprint = hashlib.sha256(json.dumps(parameters, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
        try:
            record = self.store.get(operation_id)
        except RemoteError as exc:
            if exc.code != "not_found":
                raise
            record = None
        if record:
            if record["request_fingerprint"] != fingerprint:
                raise RemoteError("request_conflict", "This request_id was already used with different input or expectations",
                                  {"session_id": id, "request_id": request_id, "operation_id": operation_id})
            if operation_id in self.step_tasks:
                return await asyncio.shield(self.step_tasks[operation_id])
            if pattern is None or record["state"] != "unknown" or id not in self.sessions:
                return record
            if record.get("input_generation") != session_record.get("input_generation", 0):
                return self.store.update(operation_id, reason="subsequent_input",
                                         advice="Later input was sent; inspect the session without replaying this request")
            send = False
        else:
            session = self.live_session(id)
            session.authorize(control_token)
            if sensitive:
                session.redactor.add(data)
            record = self.store.put({
                "id": operation_id, "kind": "session_step", "session_id": id,
                "created_by": session.redactor.structured(request_actor()),
                "target": session_record["target"], "request_id": request_id,
                "request_fingerprint": fingerprint, "state": "pending", "phase": "queued",
                "input": "[REDACTED]" if sensitive else session.redactor.clean(data),
                "pattern": session.redactor.clean(pattern) if pattern else None,
                "regex": regex, "newline": newline, "normalize": normalize,
                "can_observe_pattern": bool(pattern) and not sensitive and session.redactor.clean(pattern) == pattern,
                "sensitive": sensitive, "written": False, "outcome": "not_sent",
                "advice": "Query this request_id before deciding whether to send different input",
            })
            send = True
        session = self.live_session(id)
        session.authorize(control_token)
        task = self.launch(self._run_session_step(session, record, data, control_token, pattern,
                                                   timeout, regex, newline, sensitive, send))
        self.step_tasks[operation_id] = task
        task.add_done_callback(lambda completed: self.step_tasks.pop(operation_id, None))
        return await asyncio.shield(task)

    async def _run_session_step(self, session, record, data, token, pattern,
                                timeout, is_regex, newline, sensitive, send):
        operation_id = record["id"]
        attempted = not send
        try:
            async with session.lock:
                self.live_session(session.id)
                session.authorize(token)
                current = self.store.get(session.id)
                if send:
                    cursor = self.store.size(session.id)
                    # This commit precedes the actual write. A crash here is
                    # uncertain by design, rather than a reason to replay.
                    record = self.store.update(operation_id, state="running", phase="sending",
                                              cursor=cursor, next_offset=cursor,
                                              input_generation=current.get("input_generation", 0) + 1,
                                              outcome="unknown", started_at=time.time())
                    attempted = True
                    await self._session_send(session, data, newline, sensitive, mode="step", request_id=record["request_id"])
                    if pattern is None:
                        return self.store.update(operation_id, written=True, state="unknown", phase="unconfirmed",
                                                 next_offset=self.store.size(session.id), outcome="input_sent",
                                                 advice="Read from cursor. Input was sent without a completion condition")
                    record = self.store.update(operation_id, written=True, phase="observing")
                elif record.get("input_generation") != current.get("input_generation", 0):
                    return self.store.update(operation_id, reason="subsequent_input", outcome="unknown")
                else:
                    self.store.update(operation_id, state="running", phase="observing")
                # Re-read from the original cursor on another bounded wait.
                # This retains partial-pattern context across calls, while
                # session_wait explicitly discards context across log gaps.
                observation_options = {"normalize": True} if record.get("normalize") else {}
                observed = await self.session_wait(session.id, pattern, offset=record["cursor"],
                                                   timeout=timeout, regex=is_regex, **observation_options)
                return self.store.update(operation_id,
                    state="succeeded" if observed["matched"] else "unknown",
                    phase="matched" if observed["matched"] else "unconfirmed",
                    observation=observed, next_offset=observed["next_offset"],
                    outcome=observed["outcome"], reason=None,
                    finished_at=time.time() if observed["matched"] else None,
                    advice="Output matched; check business success criteria" if observed["matched"] else
                           "Query or repeat this same request_id to observe; do not replay input with a new ID")
        except asyncio.CancelledError:
            self.store.update(operation_id, state="unknown", phase="unconfirmed", outcome="unknown",
                              reason="local_observation_stopped")
            raise
        except Exception as exc:
            error = exc.as_dict() if isinstance(exc, RemoteError) else {"code": "session_step_error", "message": str(exc)}
            def clean(value):
                if isinstance(value, str):
                    return session.redactor.clean(value)
                if isinstance(value, dict):
                    return {key: clean(item) for key, item in value.items()}
                if isinstance(value, list):
                    return [clean(item) for item in value]
                return value
            error = clean(error)
            return self.store.update(operation_id, state="unknown" if attempted else "failed",
                                     phase="unconfirmed" if attempted else "not_sent",
                                     outcome="unknown" if attempted else "not_sent", error=error,
                                     reason="input_or_observation_error")

    def _control_event(self, session, action, **details):
        self.store.put({"id": uuid.uuid4().hex, "kind": "console_audit", "action": "session." + action,
                        "target": self.store.get(session.id).get("target"), "session_id": session.id,
                        "source": session.controller or "unclaimed", "state": "recorded", **details})
        if action != "input":
            outcome = {"claim": "owned", "release": "unclaimed", "expired": "developer_hold",
                       "abandon": "developer_hold"}.get(action, "requested")
            self.collaboration.event(session, action, outcome=outcome)

    def _record_control(self, session, action=None, *, released=False):
        changed = {}
        previous = self.store.get(session.id).get("control_changed_at")
        if action or released or previous is None:
            changed["control_changed_at"] = next_control_change(previous)
        record = self.store.update(session.id, controller=session.controller,
                          controller_source=session.controller_source if session.controller else None,
                          control_state="owned" if session.token else
                          "developer_hold" if session.developer_hold else "unclaimed",
                          control_expires_at=session.control_expires_at,
                          profile=session.redactor.structured(session.profile), **changed)
        if record.get("shared") and (action == "claim" or previous is None):
            self.shared_terminal.claimed(session)
        if action:
            self._control_event(session, action)
        elif previous is None:
            self.collaboration.event(session, "claim", outcome="owned")

    @staticmethod
    def _validate_controller(controller):
        if (not isinstance(controller, str) or not regex.fullmatch(r"agent|developer:[A-Za-z0-9_-]{16,128}", controller)):
            raise RemoteError("invalid_controller", "Use agent or a developer controller identifier")
        return controller.startswith("developer:")

    @staticmethod
    def _control_lease(lease_seconds):
        if (isinstance(lease_seconds, bool) or not isinstance(lease_seconds, (int, float))
                or not 5 <= lease_seconds <= 120):
            raise RemoteError("invalid_lease", "Developer control leases must be 5..120 seconds")
        return float(lease_seconds)

    async def session_claim(self, id, force=False, controller="agent", lease_seconds=None, source=None):
        return await self._claim_session(id, force, controller, lease_seconds, source)

    async def session_takeover(self, id, force, controller, expected_control_changed_at, *,
                               interrupt=False, expected_operation_id=None, expected_input_generation=None):
        """Change browser ownership only for the reviewed terminal state."""
        if (type(expected_control_changed_at) not in (int, float)
                or not 0 < expected_control_changed_at <= 2**53 - 1):
            raise RemoteError("invalid_params", "Review the current terminal ownership before taking control")
        if interrupt and (not force or type(expected_input_generation) is not int
                          or not 0 <= expected_input_generation <= 2**53 - 1
                          or (expected_operation_id is not None and
                              (not isinstance(expected_operation_id, str)
                               or not regex.fullmatch(r"[0-9a-f]{64}", expected_operation_id)))):
            raise RemoteError("invalid_params", "Review the current foreground command before interrupting it")
        return await self._claim_session(id, force, controller, None, None,
                                         expected_epoch=expected_control_changed_at, interrupt=interrupt,
                                         expected_operation_id=expected_operation_id,
                                         expected_input_generation=expected_input_generation)

    async def _claim_session(self, id, force, controller, lease_seconds, source, *, expected_epoch=None,
                             interrupt=False, expected_operation_id=None, expected_input_generation=None):
        identity = request_actor(source, controller=controller)
        if not isinstance(force, bool):
            raise RemoteError("invalid_params", "force must be a boolean")
        developer = self._validate_controller(controller)
        if not developer:
            if expected_epoch is not None:
                raise RemoteError("developer_control_required", "Reviewed terminal takeover is available only in the console")
            self.testing.guard_session(id, "claim")
        lease = self._control_lease(30 if lease_seconds is None else lease_seconds) if developer else None
        if not developer and lease_seconds is not None:
            raise RemoteError("invalid_lease", "A lease is only used for developer control")
        session = self.live_session(id)

        def require_reviewed_state():
            check_channel(id)
            current = self.store.get(id)
            if self.maintenance or self.closing:
                raise RemoteError("update_in_progress", "The manager is ending its sessions for an update",
                                  {"business_input": "not_sent"})
            if current.get("control_changed_at") != expected_epoch or (interrupt and session.controller != "agent"):
                raise RemoteError("control_changed", "Refresh terminal ownership before taking control",
                                  {"business_input": "not_sent"})
            if interrupt and (current.get("input_generation", 0) != expected_input_generation or
                              current.get("shell", {}).get("active_operation") != expected_operation_id):
                raise RemoteError("foreground_changed", "Terminal input changed; review the foreground before interrupting",
                                  {"business_input": "not_sent"})

        if expected_epoch is not None:
            require_reviewed_state()
        elif developer and force:
            self.testing.handoff(id)
        if not developer and (session.developer_hold or (session.controller or "").startswith("developer:")):
            raise RemoteError("developer_control", "The developer must explicitly hand this session back before CLI input can resume")
        if developer and force:
            # Stop the local observer, never send an interrupt or replay input.
            # session.step holds the input lock during its bounded observation.
            observers = [task for key, task in self.step_tasks.items()
                         if self.store.get(key).get("session_id") == id and not task.done()]
            observers += [task for task, session_id in self.control_observers.items()
                          if session_id == id and not task.done()]
            if session.leave_task and not session.leave_task.done():
                observers.append(session.leave_task)
            for task in observers:
                task.cancel()
            if observers:
                await asyncio.gather(*observers, return_exceptions=True)
        async with session.lock:
            self.live_session(id)
            if expected_epoch is not None:
                require_reviewed_state()
            if not developer and (session.developer_hold or (session.controller or "").startswith("developer:")):
                raise RemoteError("developer_control", "The developer must explicitly hand this session back")
            owner = self.shared_terminal.owners.get(session)
            if not developer and owner and (identity.get("id") != owner or
                    request_actor().get("id") not in (None, owner)):
                raise RemoteError("shared_session_busy", "Another conversation owns this shared terminal",
                                  {"session_id": id, "business_input": "not_sent"})
            if session.token and not force:
                raise RemoteError("session_busy", "Another controller owns this session; explicit takeover required")
            if interrupt:
                self.testing.guard_session(id, "write", developer=True)
                if expected_operation_id and await self.shell_commands.foreground_completed(session, expected_operation_id):
                    raise RemoteError("foreground_changed", "The reviewed command has already completed; refresh the terminal",
                                      {"business_input": "not_sent"})
                # Checking the foreground above may have yielded to a revocation.
                require_reviewed_state()
            if expected_epoch is not None and developer and force:
                self.testing.handoff(id)
            self._grant_control(session, controller, identity, lease)
            result = {}
            if interrupt:
                # The Agent's old lease is revoked before any signal and the
                # same lock fences browser and Agent writes until it returns.
                receipt = await self.shell_commands.interrupt_locked(session, tolerate_uncertainty=True)
                result["interrupt"] = {"outcome": "sent" if receipt["written"] else "unknown",
                                       "operation_id": receipt["operation_id"], "process_state": "unknown"}
            return {**self.session_get(id), **result, "control_token": session.token}

    def _grant_control(self, session, controller, identity, lease):
        session.token = "rmg_" + secrets.token_urlsafe(32)
        session.controller = controller
        session.controller_source = session.redactor.structured(identity)
        session.control_expires_at = time.time() + lease if lease is not None else None
        session.developer_hold = lease is not None
        self._record_control(session, "claim")

    async def session_heartbeat(self, id, control_token, lease_seconds=30):
        lease = self._control_lease(lease_seconds)
        session = self.live_session(id)
        # No await or terminal input: atomic on the manager's event loop. A
        # long prompt observation must not block renewal of its own lease.
        session.authorize(control_token)
        if not (session.controller or "").startswith("developer:"):
            raise RemoteError("invalid_controller", "Only a developer lease needs a heartbeat")
        session.control_expires_at = time.time() + lease
        record = self.store.get(id)
        record["control_expires_at"] = session.control_expires_at
        self.collaboration.typing.heartbeat(record)
        return {"id": id, "controller": session.controller, "control_state": "owned",
                "control_expires_at": session.control_expires_at}

    async def session_release(self, id, control_token, resume=True, *, next_agent=None, smart=False,
                              confirmation=None, expected_control_changed_at=None):
        if not isinstance(resume, bool):
            raise RemoteError("invalid_params", "resume must be a boolean")
        if (type(smart) is not bool or smart and not resume
                or confirmation is not None and (not smart or not isinstance(confirmation, str)
                                                  or not regex.fullmatch("[0-9a-f]{64}", confirmation))):
            raise RemoteError("invalid_params", "Choose a valid handback review")
        session = self.sessions.get(id)
        if not session:
            raise RemoteError("session_disconnected", "No live session")
        async with session.lock:
            session.authorize(control_token)
            by_developer = (session.controller or "").startswith("developer:")
            risk = None
            if smart:
                if not by_developer:
                    raise RemoteError("developer_control_required", "Only the current console can review handback")
                review, risk = self.collaboration.review_release(
                    session, expected_control_changed_at, next_agent, confirmation)
                if review:
                    return {"id": id, "released": False, "review": review}
            if next_agent is not None:
                if not by_developer or not resume:
                    raise RemoteError("developer_control_required", "Only the current developer can choose a conversation")
                self.shared_terminal.assign(session, next_agent)
            self._control_event(session, "release" if resume else "abandon")
            session.token = None
            session.controller = None
            session.control_expires_at = None
            session.developer_hold = not resume
            self._record_control(session, released=True)
            record = self.store.get(id)
            changed_at = record["control_changed_at"]
            result = {"id": id, "released": True, "control_state": "unclaimed" if resume else "developer_hold",
                      "control_changed_at": changed_at}
            if record.get("shared"):
                if by_developer and resume:
                    session.input_state.smart_handoff = smart
                self.shared_terminal.released(session, by_developer, resume, changed_at, risk=risk)
                result["handoff"] = self.shared_terminal.handoff(session)
                if session.handoff_summary:
                    result["handoff_summary"] = session.handoff_summary.copy()
        return result

    async def session_close(self, id, control_token):
        session = self.sessions.get(id)
        if not session:
            record = self.session_get(id)
            if record.get("state") in {"closed", "disconnected"}:
                # No live terminal is affected. Preserve the disconnect evidence
                # and acknowledge that the requested connection is already gone.
                return {"id": id, "state": "closed", "written": False,
                        "outcome": "already_disconnected", "observed_state": record["state"],
                        "remote_process_state": "unknown"}
            raise RemoteError("session_disconnected", "No live session")
        self.testing.guard_session(id, "close", developer=(session.controller or "").startswith("developer:"))
        session.authorize(control_token)
        closed = await self.close_session_resources(session, control_token=control_token)
        return {"id": id, "state": "closed", "remote_process_state": "unknown", "cleanup": closed}

    async def session_resize(self, id, control_token, cols, rows):
        if not 1 <= cols <= 1000 or not 1 <= rows <= 1000:
            raise RemoteError("invalid_size", "Terminal dimensions must be 1..1000")
        session = self.live_session(id)
        async with session.lock:
            self.live_session(id)
            session.authorize(control_token)
            await self._resize_locked(session, cols, rows)
        return {"id": id, "cols": cols, "rows": rows}

    async def _resize_locked(self, session, cols, rows):
        result = session.terminal.resize(cols, rows)
        if inspect.isawaitable(result):
            await result
        self.store.update(session.id, cols=cols, rows=rows)
        self.collaboration.event(session, "resize", cols=cols, rows=rows, outcome="resized")

    async def session_leave(self, id, control_token):
        session = self.live_session(id)
        self.testing.guard_session(id, "leave", developer=(session.controller or "").startswith("developer:"))
        session = self.live_session(id)
        session.authorize(control_token)
        if not session.profile.get("exit"):
            raise RemoteError("profile_exit_missing", "No exit command is configured; use session.write explicitly")
        if not session.leave_task or session.leave_task.done():
            session.leave_task = self.launch(self._session_leave(session, control_token))
        # A client's lost response must not cancel the observation and cause a
        # second exit to be sent into the newly exposed outer shell.
        return await asyncio.shield(session.leave_task)

    async def _session_leave(self, session, control_token):
        id = session.id
        async with session.lock:
            self.live_session(id)
            session.authorize(control_token)
            return await self._session_leave_locked(session)

    async def _session_leave_locked(self, session, timeout=None):
        """Reuse the exit intent under the caller's authorized input lock."""
        id = session.id
        record = self.store.get(id)
        if record.get("state_label") == "outer_prompt_matched":
            return {"id": id, "written": False, "outcome": "already_left", "cursor": self.store.size(id)}
        previous = record.get("last_leave", {})
        repeated = previous.get("input_generation") == record.get("input_generation", 0)
        if repeated:
            cursor = previous["cursor"]
        else:
            cursor = self.store.size(id)
            # Remember intent before sending so a failed write is not an
            # invitation to blindly send the same exit command again.
            self.store.update(id, last_leave={"cursor": cursor,
                              "input_generation": record.get("input_generation", 0) + 1})
            await self._session_send(session, session.profile["exit"], True, False, mode="leave")
        result = {"id": id, "written": not repeated,
                  "outcome": "unknown" if repeated else "input_sent", "cursor": cursor}
        state_label = "unknown"
        if session.profile.get("exit_prompt"):
            observed = await self.session_wait(id, session.profile["exit_prompt"], offset=cursor,
                                               timeout=session.profile.get("timeout", 15) if timeout is None else timeout,
                                               regex=True)
            result["observation"] = observed
            if observed["matched"]:
                state_label = "outer_prompt_matched"
                result["outcome"] = "outer_prompt_matched"
        self.store.update(id, state_label=state_label)
        self.collaboration.event(session, "leave", cursor=cursor, next_offset=self.store.size(id), outcome=result["outcome"])
        return result

    def jobs(self, target):
        from .jobs import JobClient
        return JobClient(self.connection_target(target, "job"))

    def connection_target(self, target, action, binding=None, *, channel=None):
        """Capture the reviewed identity and the actual transport config together."""
        with self.config.lock:
            if binding is None:
                binding = self.target_check_binding(target)
            cfg = self.config.target(target, action)
            if channel is None:
                channel = {"transfer": "transfer", "check": "both", "job": "both"}.get(action, "terminal")
            self.console.administration.device_packages.guard_connection(binding["target_generation"], cfg, channel=channel)
        return transports.ConnectionTarget(cfg, lambda channel: self.monitoring.connected(target, binding, channel),
                                           home=self.config.home)

    def target_check_binding(self, target, expected_generation=None, expected_fingerprint=None, *, reconcile=True):
        """Bind observations to this device incarnation and the configuration checked."""
        with self.config.lock:
            generation = self.lifecycle.current(target, reconcile=reconcile)
            config = self.config.read()["targets"][target]
            fingerprint = checked_binding(config, generation)["target_config_fingerprint"]
            if expected_generation is not None or expected_fingerprint is not None:
                if not all(isinstance(v, str) and v for v in (expected_generation, expected_fingerprint)):
                    raise RemoteError("invalid_params", "Provide both expected target generation and configuration fingerprint")
                if (generation, fingerprint) != (expected_generation, expected_fingerprint):
                    raise RemoteError("target_binding_changed", "Device configuration changed; refresh the target before connecting")
        return {"target_generation": generation, "target_config_fingerprint": fingerprint}

    @track_remote("job.install", "mutation")
    async def job_install(self, target, expected_revision=None, expected_target_generation=None):
        self.testing.guard_target(target, "job.install")
        with self.config.lock:
            self._helper_storage_binding(target, expected_revision, expected_target_generation)
            client = self.jobs(target)
        return await client.install()

    def _helper_storage_binding(self, target, revision=None, generation=None):
        current = self.config._revision(self.config.read())
        if revision is not None and revision != current:
            raise RemoteError("config_conflict", "Configuration changed; review the device before using Helper",
                              {"revision": current})
        if generation is not None:
            self.lifecycle.require(target, generation)
        return {"revision": current, **self.target_check_binding(target)}

    def _helper_relocation(self, target, report):
        from .jobs import job_directory_required
        generation = self.lifecycle.current(target)
        blockers = []
        if any(r.get("target") == target and r.get("target_generation") == generation
               and job_directory_required(r) for r in self.store.list("job_reference")):
            blockers.append("此设备已有作业记录。请保留原 Helper 目录，避免旧任务失去查询入口。")
        current = next((c for c in report.get("candidates", []) if c.get("configured")), {})
        if current.get("existing_helper") or current.get("existing_jobs"):
            blockers.append("原目录已有 Helper 或任务数据。此入口不会搬迁已有安装；可继续检查或更新原目录。")
        elif current.get("history_status") != "absent":
            blockers.append("无法确认原目录是否保留任务数据。请恢复原目录访问权限后再检查，不会把无法读取当作没有记录。")
        runtime = self.lifecycle.describe(target)
        if runtime["blockers"] or runtime["closeable_sessions"] or runtime["unknown_records"]:
            blockers.append("设备还有活动连接、正在进行或结果未知的操作。结束或核实后再更换目录。")
        return {"allowed": not blockers, "blockers": blockers}

    async def job_storage(self, target, paths=None, expected_revision=None, expected_target_generation=None):
        """Probe storage with disposable private write tests, never switch directories."""
        if paths is not None and (not isinstance(paths, list) or not 1 <= len(paths) <= 8
                or any(not isinstance(p, str) or not p.startswith("/") or len(p) > 4096
                       or any(ord(c) < 32 or ord(c) == 127 for c in p) for p in paths)):
            raise RemoteError("invalid_directory", "Choose one to eight absolute directories")
        self.testing.guard_target(target, "job.install")
        with self.config.lock:
            binding = self._helper_storage_binding(target, expected_revision, expected_target_generation)
            client = self.jobs(target)
        with self.lifecycle.activity(target, "job.storage", "mutation"):
            report = await client.storage()
            for index, candidate in enumerate(report.get("candidates", [])):
                candidate["configured"] = index == 0
            if paths:
                extra = await client.storage(paths)
                if any((report.get("execution") or {}).get(field) != (extra.get("execution") or {}).get(field)
                       for field in ("uid", "home")):
                    raise RemoteError("helper_storage_identity_changed", "The execution account or HOME changed between directory checks",
                                      {"execution": extra.get("execution")})
                seen = {c["path"] for c in report["candidates"]}
                report["candidates"].extend({**c, "configured": False} for c in extra["candidates"] if c["path"] not in seen)
        with self.config.lock:
            self._helper_storage_binding(target, binding["revision"], binding["target_generation"])
            report = Redactor(target_secrets(client.target)).structured(report)
            plan_id = "helper-storage-" + uuid.uuid4().hex
            result = {**report, **binding, "target": target, "plan_id": plan_id,
                      "expires_at": time.time() + 300, "relocation": self._helper_relocation(target, report)}
            # One latest plan per device bounds local state. A replacement check
            # invalidates any old click; successful/failed plans cannot replay.
            key = "helper-storage-plan-" + hashlib.sha256((target + ":" + binding["target_generation"]).encode()).hexdigest()[:24]
            try:
                previous = self.store.get(key)
            except RemoteError:
                previous = {}
            if previous.get("state") == "applying":
                raise RemoteError("helper_storage_busy", "An installation is in progress; check its result before checking directories again")
            self.store.put({"id": key, "kind": "helper_storage_plan", "state": "ready", **result})
            return result

    async def job_storage_install(self, target, plan_id, path, expected_revision,
                                  expected_target_generation, confirmed=False):
        if confirmed is not True:
            raise RemoteError("confirmation_required", "Confirm the selected directory and its persistence limits before installation")
        self.testing.guard_target(target, "job.install")
        key = "helper-storage-plan-" + hashlib.sha256((target + ":" + str(expected_target_generation)).encode()).hexdigest()[:24]
        with self.config.lock:
            try:
                plan = self.store.get(key)
            except RemoteError:
                raise RemoteError("helper_storage_plan_expired", "Check available directories before installing") from None
            if plan.get("plan_id") != plan_id or plan.get("expires_at", 0) < time.time():
                raise RemoteError("helper_storage_plan_expired", "Directory check expired; check again")
            if plan.get("state") != "ready":
                raise RemoteError("helper_storage_plan_used", "This installation was already attempted; check Helper status before another action")
            binding = self._helper_storage_binding(target, expected_revision, expected_target_generation)
            if any(plan.get(k) != binding[k] for k in binding):
                raise RemoteError("config_conflict", "Device configuration changed after the directory check")
            candidate = next((c for c in plan["candidates"] if c.get("resolved_path", c["path"]) == path), None)
            if not candidate or candidate.get("writable") is not True:
                raise RemoteError("helper_storage_unverified", "Select a directory which passed the actual write check")
            changing = not candidate.get("configured", False)
            if changing:
                relocation = self._helper_relocation(target, plan)
                if not relocation["allowed"]:
                    raise RemoteError("helper_storage_change_blocked", "保留原 Helper 目录，避免旧任务失去查询入口。", relocation)
            self.store.update(key, state="applying")
            client = self.jobs(target)
            saved = {**binding, "helper_dir": client.helper_dir,
                     "configuration_saved": False, "config_saved": False}
        installed = False
        try:
            def same_identity(report):
                observed = report.get("execution") or {}
                reviewed = plan.get("execution") or {}
                if reviewed.get("uid") is None or any(observed.get(field) != reviewed.get(field) for field in ("uid", "home")):
                    raise RemoteError("helper_storage_identity_changed", "The execution account or HOME changed; check directories again",
                                      {"execution": observed})
            current = next(c for c in plan["candidates"] if c.get("configured"))
            old_path = current.get("resolved_path", current["path"])
            with self.lifecycle.activity(target, "job.storage.recheck", "mutation"):
                if old_path:
                    fresh = await client.storage(list(dict.fromkeys([old_path, path])))
                    for item in fresh["candidates"]:
                        item["configured"] = item.get("resolved_path", item["path"]) == old_path
                else:
                    # Missing HOME has no old absolute path to pass to the
                    # custom-path API. Re-resolve the configured directory and
                    # separately probe the reviewed selection.
                    fresh = await client.storage()
                    for index, item in enumerate(fresh["candidates"]):
                        item["configured"] = index == 0
                    chosen = await client.storage([path])
                    same_identity(chosen)
                    fresh["candidates"].extend({**item, "configured": False} for item in chosen["candidates"])
            same_identity(fresh)
            checked = next((c for c in fresh["candidates"] if c.get("resolved_path", c["path"]) == path), {})
            if checked.get("writable") is not True:
                raise RemoteError("helper_storage_unverified", "Directory permissions changed; check available directories again", fresh)
            with self.config.lock:
                self._helper_storage_binding(target, expected_revision, expected_target_generation)
                if self.store.get(key).get("plan_id") != plan_id:
                    raise RemoteError("helper_storage_plan_expired", "A newer directory check replaced this plan")
                if changing:
                    if not any(c.get("configured") for c in fresh["candidates"]):
                        raise RemoteError("helper_storage_unverified", "Cannot verify the previous Helper directory")
                    relocation = self._helper_relocation(target, fresh)
                    if not relocation["allowed"]:
                        raise RemoteError("helper_storage_change_blocked", "保留原 Helper 目录，避免旧任务失去查询入口。", relocation)
                    # Release the probe reservation before the configuration
                    # transaction so the operation does not block its own edit.
                    await self.console.call("target.patch", {"name": target, "patch": {"helper_dir": path},
                        "expected_revision": expected_revision, "expected_target_generation": expected_target_generation,
                        "dry_run": False})
                client = self.jobs(target)
                saved = {**self._helper_storage_binding(target), "helper_dir": client.helper_dir,
                         "configuration_saved": changing, "config_saved": changing}
            with self.lifecycle.activity(target, "job.storage.install", "mutation"):
                result = await client.install(expected_execution=plan["execution"], expected_directory=path)
                installed = bool(result.get("verified"))
                health = await self.job_health(target, saved["revision"], saved["target_generation"])
                result = {**result, **saved, "health": health, "target": target}
                self.store.update(key, state="succeeded", result=result)
                return result
        except BaseException as exc:
            self.store.update(key, state="failed" if isinstance(exc, RemoteError) else "unknown")
            if isinstance(exc, RemoteError):
                details = {"execution": plan.get("execution"), **exc.details, **saved, "installed": installed}
                raise RemoteError(exc.code, exc.message, Redactor(target_secrets(client.target)).structured(details)) from exc
            raise

    @track_remote("job.health")
    async def job_health(self, target, expected_revision=None, expected_target_generation=None):
        # Bind the click and the connection snapshot under the same config lock;
        # old cards must never inspect a replacement device with the same name.
        with self.config.lock:
            if expected_revision is not None and self.config._revision(self.config.read()) != expected_revision:
                raise RemoteError("config_conflict", "Configuration changed; refresh before checking Helper")
            if expected_target_generation is not None:
                self.lifecycle.require(target, expected_target_generation)
            binding = self.target_check_binding(target)
            client = self.jobs(target)
        key = "storage-" + hashlib.sha256((target + ":" + binding["target_generation"]).encode()).hexdigest()[:24]
        try:
            health = await client.health()
        except Exception as exc:
            error = exc.as_dict() if isinstance(exc, RemoteError) else {
                "code": "helper_health_failed", "message": "Unable to check helper storage; retry the connection check."}
            if client is not None:
                error = Redactor(target_secrets(client.target)).structured(error)
            self.store.put({"id": key, "kind": "storage_health", "target": target, **binding,
                            "state": "error", "available": False, "error": error, "checked_at": time.time()})
            raise
        result = {"target": target, **health, **binding, "available": True,
                  "state": "needs_attention" if health.get("space_ready") is False else "ready", "checked_at": time.time()}
        self.store.put({"id": key, "kind": "storage_health", **result})
        return result

    def _check_job_target(self, target, generation, fingerprint):
        if generation is not None or fingerprint is not None:
            self.target_check_binding(target, generation, fingerprint)

    @track_remote("job.cleanup", "mutation")
    async def job_cleanup(self, target, job_ids, apply=False, expected_plan=None,
            *, expected_target_generation=None, expected_target_config_fingerprint=None):
        self._check_job_target(target, expected_target_generation, expected_target_config_fingerprint)
        for job_id in job_ids:
            self.lifecycle.require_job(target, job_id)
        return {"target": target, **await self.jobs(target).cleanup(job_ids, apply, expected_plan)}

    @track_remote("job.start", "mutation")
    async def job_start(self, target, command, cwd=None, env=None, job_id=None, request_id=None,
            *, expected_target_generation=None, expected_target_config_fingerprint=None):
        self._check_job_target(target, expected_target_generation, expected_target_config_fingerprint)
        intent, previous = start_intent(self, "job_reference", target, request_id, [command, cwd, env or {}, job_id])
        if previous is not None:
            return {**previous.get("result", {}), "target": target, "job_id": previous["job_id"],
                    "state": previous["state"], "operation_id": previous["id"],
                    "request_id": request_id, "duplicate": True}
        self.testing.guard_target(target, "job.start")
        client = self.jobs(target)
        job_id = job_id or intent.get("id") or uuid.uuid4().hex
        self.lifecycle.require_job(target, job_id)
        ref = self.new_operation("job_reference", target, job_id=job_id, **intent)
        try:
            result = await client.start(command, cwd=cwd, env=env, job_id=job_id)
        except Exception as exc:
            error = exc.as_dict() if isinstance(exc, RemoteError) else {
                "code": "job_error", "message": "Unable to confirm the job submission", "details": {"outcome": "unknown"}}
            rejected = definite_rejection(error)
            self.store.update(ref["id"], state="failed" if rejected else "unknown", error=error)
            details = error.get("details", {})
            raise RemoteError(error["code"], error["message"],
                              {**details, "job_id": job_id, "operation_id": ref["id"],
                               "advice": details.get("advice") or details.get("recovery") or
                               ("Inspect the rejected submission" if rejected else "Query this job ID before deciding whether to submit again")}) from exc
        self.store.update(ref["id"], state=result.get("state", "unknown"), result=result, observed_at=time.time())
        return {"target": target, "operation_id": ref["id"], **result,
                **({"request_id": request_id} if request_id is not None else {})}

    @track_remote("job.status")
    async def job_status(self, target, job_id,
            *, expected_target_generation=None, expected_target_config_fingerprint=None):
        self._check_job_target(target, expected_target_generation, expected_target_config_fingerprint)
        generation = self.lifecycle.require_job(target, job_id)
        result = {"target": target, **await self.jobs(target).status(job_id)}
        references = self.store.job_references(target, job_id, generation)
        observable = [r for r in references if not definite_rejection(r.get("error", {}))]
        if references and not observable:
            # The remote ID exists independently of the rejected attempt.
            observable.append(self.new_operation("job_reference", target, job_id=job_id, created_by=session_source()))
        with self.store.db:
            observed_at = time.time()
            for record in observable:
                self.store.write_record({**record, "state": result["state"], "result": result, "observed_at": observed_at})
            for record in references:
                if record.get("result") and definite_rejection(record.get("error", {})):
                    # Older releases attached observations of the occupying job
                    # to rejected attempts. Link to its independently updated
                    # record while preserving the original submission error.
                    record.pop("result")
                    record.pop("observed_at", None)
                    self.store.write_record({**record, "state": "failed", "observed_job_operation_id": observable[0]["id"]})
        return result

    @track_remote("job.list")
    async def job_list(self, target,
            *, expected_target_generation=None, expected_target_config_fingerprint=None):
        self._check_job_target(target, expected_target_generation, expected_target_config_fingerprint)
        return await self.jobs(target).list()

    @track_remote("job.logs")
    async def job_logs(self, target, job_id, stream="stdout", offset=0, limit=65536,
            *, expected_target_generation=None, expected_target_config_fingerprint=None):
        self._check_job_target(target, expected_target_generation, expected_target_config_fingerprint)
        self.lifecycle.require_job(target, job_id)
        cfg = self.config.target(target, "job")
        client = self.jobs(target)
        encoding = cfg.get("encoding", "utf-8")
        known = [s.encode(encoding) for s in target_secrets(cfg)]
        if not known:
            return await client.logs(job_id, stream=stream, offset=offset, limit=limit)
        if not isinstance(offset, int) or offset < 0 or not isinstance(limit, int) or not 1 <= limit <= 262144:
            raise RemoteError("invalid_range", "Invalid log byte range")
        padding = max(map(len, known)) - 1
        if padding > 8192:
            # Do not expose slices of exceptionally long known credentials.
            result = await client.logs(job_id, stream=stream, offset=offset, limit=limit)
            result.pop("data_base64", None)
            result["data"] = "[REDACTED: credential exceeds safe display window]"
            return result
        start = max(0, offset - padding)
        first = await client.logs(job_id, stream=stream, offset=start, limit=min(262144, limit + 2 * padding))
        start = first["offset"]
        requested = offset
        offset = max(offset, start)
        data = base64.b64decode(first["data_base64"])
        snapshot = first["snapshot_size"]
        if offset > snapshot:
            raise RemoteError("log_offset_range", "Offset is past the current log snapshot", {"snapshot_size": snapshot})
        end = min(offset + limit, snapshot)
        wanted = min(end + padding, snapshot)
        while start + len(data) < wanted:
            next_part = await client.logs(job_id, stream=stream, offset=start + len(data),
                                          limit=min(262144, wanted - start - len(data)))
            if next_part["offset"] != start + len(data):
                raise RemoteError("log_changed_during_read", "Log rotated during redaction; retry the same cursor")
            more = base64.b64decode(next_part["data_base64"])
            if not more:
                break
            data += more
        safe = bytearray(data)
        if start > 0 and start == first.get("base_offset", -1):
            # A credential may begin in evicted bytes; conceal the uncertain prefix.
            safe[:min(padding, len(safe))] = b"*" * min(padding, len(safe))
        for secret in known:
            at = data.find(secret)
            while at >= 0:
                safe[at:at + len(secret)] = b"*" * len(secret)
                at = data.find(secret, at + 1)
            if start + len(data) >= snapshot:
                # A running command may have printed only a prefix of a
                # credential so far. Mask that suffix now: later reads cannot
                # retract bytes already returned to an Agent. Keep byte counts
                # unchanged so callers can continue from the original cursor.
                for length in range(min(len(secret) - 1, len(data)), 0, -1):
                    if data.endswith(secret[:length]):
                        safe[-length:] = b"*" * length
                        break
        view = bytes(safe[offset - start:end - start])
        return {**first, "data": view.decode(encoding, errors="replace"),
                "data_base64": base64.b64encode(view).decode(), "offset": offset, "next_offset": end,
                "eof": end >= snapshot, "snapshot_size": snapshot, "redacted": True,
                "gap": first.get("gap", False) or offset > requested}

    @track_remote("job.cancel", "mutation")
    async def job_cancel(self, target, job_id,
            *, expected_target_generation=None, expected_target_config_fingerprint=None):
        self._check_job_target(target, expected_target_generation, expected_target_config_fingerprint)
        self.lifecycle.require_job(target, job_id)
        return await self.jobs(target).cancel(job_id)

    async def close(self):
        if self.closed:
            return
        if self.update_shutdown and self.update_shutdown.task and not self.update_shutdown.task.done():
            await asyncio.wait({self.update_shutdown.task}, timeout=32)
        self.closing = True
        for session in self.sessions.values():
            session.changed.set()
        await asyncio.sleep(0)
        await self.workflows.close()
        if hasattr(self, "_extensions"):
            await self.extensions.close()
        await self.monitoring.close()
        await self.testing.close()
        for session in list(self.sessions.values()):
            await session.terminal.close()
        for task in self.tasks - self.connection_cleanups:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.console.close()
        await self.collaboration.typing.close()
        self.store.close()
        self.closed = True

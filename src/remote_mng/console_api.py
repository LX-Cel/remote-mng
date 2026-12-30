"""Bounded developer actions shared with the manager, never a browser RPC tunnel.

The browser holds a per-tab controller identifier. Terminal control credentials
remain in this module, and every use is checked against the manager's lease.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
import uuid

from aiohttp import web

from .activity import FILTERS as ACTIVITY_FILTERS
from .console_http import (
    console_name,
    console_number,
    console_result,
    public_console_result,
    public_target_report,
    read_console_object,
    resolve_value,
)
from .device_groups import GROUP_FIELDS
from .errors import RemoteError
from .redact import public_record
from .session_identity import REQUEST_SOURCE


_ADMIN_FIELDS = {
    **GROUP_FIELDS,
    "storage.cleanup": {"keep_days", "apply", "expected_plan"},
    "target.get": {"name"},
    "target.enroll": {"connection"},
    "target.rename": {"name", "display_name", "expected_target_generation", "expected_display_name"},
    "target.ssh-preview": {"connection"},
    "target.save": {"name", "config", "mode", "password", "connection_passwords", "remember_password", "expected_credential_revision",
                    "expected_revision", "expected_target_generation", "expected_target_config_fingerprint", "dry_run"},
    "target.password.save": {"name", "password", "remember_password", "expected_revision", "dry_run", "request_id",
                             "endpoint", "expected_target_generation", "expected_target_config_fingerprint", "expected_credential_revision"},
    "target.password.set": {"name", "password", "endpoint", "expected_revision", "expected_generation",
                            "expected_fingerprint", "request_id"},
    "target.password.status": {"name", "request_id"},
    "target.create": {"name", "config", "expected_revision", "dry_run"},
    "target.patch": {"name", "patch", "expected_revision", "expected_target_generation", "dry_run"},
    "target.delete": {"name", "expected_revision", "dry_run", "plan_id", "close_sessions", "acknowledge_unknown"},
    "profile.get": {"name"},
    "profile.create": {"name", "config", "expected_revision", "dry_run"},
    "profile.patch": {"name", "patch", "expected_revision", "dry_run"},
    "profile.delete": {"name", "expected_revision", "dry_run"},
    "credential.set": {"name", "value"},
    "credential.delete": {"name", "expected_revision", "confirmed"},
    "vault.setup": {"passphrase"},
    "vault.unlock": {"passphrase"},
    "vault.lock": set(),
    "hostkey.probe": {"name", "route", "expected_target_generation", "expected_target_config_fingerprint"},
    "hostkey.trust": {"probe_id", "fingerprint", "expected_revision", "confirmed", "replace", "dry_run"},
    "settings.patch": {"patch", "expected_revision", "dry_run"},
    "config.export": set(),
    "config.import": {"config", "expected_revision", "dry_run"},
    "config.backups": set(),
    "config.restore": {"backup", "expected_revision", "dry_run"},
    "template.get": {"name"},
    "template.create": {"name", "config", "expected_revision", "dry_run"},
    "template.patch": {"name", "patch", "expected_revision", "dry_run"},
    "template.delete": {"name", "expected_revision", "dry_run"},
    "template.run": {"name", "target", "request_id", "expected_revision", "dry_run"},
}
_SECRET_FIELDS = {"control_token", "ui_token", "token", "password", "connection_passwords", "passphrase", "value", "data_base64"}


def _admin_public(value, *, group_members=None):
    """Administration returns safe DTOs; credential *references* are editable."""
    if isinstance(value, dict):
        if value is group_members:
            # These keys are device aliases (which can include "password" or "token").
            return {alias: group_id for alias, group_id in value.items()
                    if isinstance(group_id, str) and re.fullmatch(r"[0-9a-f]{32}", group_id)}
        return {key: _admin_public(item, group_members=group_members)
                for key, item in value.items() if key.lower() not in _SECRET_FIELDS}
    if isinstance(value, (list, tuple)):
        return [_admin_public(item) for item in value]
    return value


def install_console_api(app, manager, *, streams=None, local=False, editor_token=None):
    """Register explicit console capabilities under dashboard authentication."""
    # Opaque terminal tokens are never returned to browser scripts or persisted.
    owners = {}
    input_requests = {}
    claim_requests = {}
    open_requests = {}

    def release_sessions(ids):
        released = sum(owners.pop(id, None) is not None for id in ids)
        cleared = 0
        for requests in (input_requests, claim_requests):
            keys = [key for key in requests if key[0] in ids]
            for key in keys:
                requests.pop(key, None)
            cleared += len(keys)
        return {"console_leases": released, "console_requests": cleared}

    if hasattr(manager, "session_cleanup_handlers"):
        manager.session_cleanup_handlers.append(release_sessions)
        async def unregister_runtime_cleanup(application):
            if release_sessions in manager.session_cleanup_handlers:
                manager.session_cleanup_handlers.remove(release_sessions)
            owners.clear()
            input_requests.clear()
            claim_requests.clear()
        app.on_cleanup.append(unregister_runtime_cleanup)

    def controller(request):
        value = request.headers.get("X-RMG-Controller", "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", value):
            raise RemoteError("controller_required", "A random per-tab controller identifier is required")
        return value

    def audit(action, request, params, *, state="succeeded", error=None):
        store = getattr(manager, "store", None)
        if not store or not hasattr(store, "put"):
            return
        record = {"id": "console-" + uuid.uuid4().hex, "kind": "console_audit",
                  "action": action, "source": "developer_console" if request is not None else "editor", "state": state,
                  "observed_at": time.time()}
        # Deliberately record intent and identifiers, never arbitrary form input.
        for field in ("name", "target", "id", "request_id", "dry_run", "apply", "abandon"):
            value = params.get(field)
            if isinstance(value, (str, bool)):
                # Audit storage keys must never replace the resource record.
                record["resource_id" if field == "id" else field] = value[:128] if isinstance(value, str) else value
        if error:
            record["error_code"] = error
        if action == "session.heartbeat" and state == "succeeded" and hasattr(manager, "collaboration"):
            manager.collaboration.typing.heartbeat(record)
            return
        store.put(record)

    async def perform(action, request, params, function):
        source_token = REQUEST_SOURCE.set("developer_console")
        try:
            try:
                value = await resolve_value(function())
            except RemoteError as exc:
                audit(action, request, params, state="failed", error=exc.code)
                raise
            except Exception:
                audit(action, request, params, state="failed", error="internal_error")
                raise
            audit(action, request, params)
            return value
        finally:
            REQUEST_SOURCE.reset(source_token)

    async def administration(request):
        service = getattr(manager, "console", None)
        if service is None:
            raise RemoteError("console_unavailable", "Restart the manager to enable developer configuration")
        if request.method == "GET":
            if request.query:
                raise RemoteError("invalid_params", "Console state does not accept query parameters")
            value = await resolve_value(service.call("state", {}))
            if local and hasattr(service, "administration"):
                value["folded_groups"] = service.administration.device_groups.folded_groups()
            members = value.get("device_groups", {}).get("members")
            return console_result(_admin_public(value, group_members=members))
        action = request.match_info["action"]
        if action not in _ADMIN_FIELDS:
            raise web.HTTPNotFound()
        # A complete exported configuration may be larger than an individual
        # form. The administration layer separately validates its 2 MiB limit.
        limit = 2 * 1024 * 1024 + 4096 if action == "config.import" else 262144
        params = await read_console_object(request, _ADMIN_FIELDS[action], limit=limit)
        if action == "target.password.save" and params.get("dry_run", True) is False and not reviewed_binding(params):
            raise RemoteError("invalid_params", "Review the device identity before updating a password")
        if action == "device_group.list":
            value = await resolve_value(service.call(action, params))
        else:
            value = await perform(action, request, params, lambda: service.call(action, params))
        if action in GROUP_FIELDS:
            return console_result(_admin_public(value, group_members=value.get("members")))
        return console_result(_admin_public(value))

    async def group_view(request):
        if request.query:
            raise RemoteError("invalid_params", "Group display preferences do not accept query parameters")
        data = await read_console_object(request, {"groups", "folded"}, limit=160 * 1024)
        if manager.maintenance or manager.closing:
            raise RemoteError("update_in_progress", "The manager is stopping")
        manager.console.administration.device_groups.set_folded(data.get("groups"), data.get("folded"))
        return console_result({"ok": True})

    async def monitor(request):
        target = console_name(request.match_info["name"])
        action = request.match_info.get("action", "status")
        if request.method == "GET":
            if action == "events":
                if set(request.query) - {"before", "limit"}:
                    raise RemoteError("invalid_params", "不支持的时间线查询参数。")
                try:
                    params = {key: int(value) for key, value in request.query.items()}
                except ValueError:
                    raise RemoteError("invalid_params", "时间线游标和条数应为整数。") from None
            else:
                if request.query:
                    raise RemoteError("invalid_params", "状态查询不支持参数。")
                params = {}
        else:
            if request.query:
                raise RemoteError("invalid_params", "监测操作不接受查询参数。")
            binding_fields = {"expected_generation", "expected_config_fingerprint"}
            allowed = binding_fields | {"settings", "expected_revision"} if action == "configure" else binding_fields
            params = await read_console_object(request, allowed)
            if action == "refresh" and params and params.keys() != binding_fields:
                raise RemoteError("invalid_params", "请提供完整的设备身份。")
            if any(not isinstance(params[k], str) or not params[k] for k in params.keys() & binding_fields):
                raise RemoteError("monitor_conflict", "请刷新设备状态后重试。")
            if action == "configure" and not {"settings", "expected_revision", "expected_generation"} <= params.keys():
                raise RemoteError("monitor_conflict", "请刷新设备状态后保存监测设置。")
            if action == "configure" and type(params["expected_revision"]) is not int:
                raise RemoteError("monitor_conflict", "请刷新设备状态后保存监测设置。")
        return public_console_result(await manager.dispatch("monitor." + action, {"target": target, **params}))

    app.router.add_get("/ui/api/targets/{name}/monitor", monitor)
    app.router.add_get("/ui/api/targets/{name}/monitor/{action:events}", monitor)
    app.router.add_post("/ui/api/targets/{name}/monitor/{action:configure|refresh}", monitor)

    async def environment(request):
        target = console_name(request.match_info["name"])
        if request.query:
            raise RemoteError("invalid_params", "Target environment does not accept query parameters")
        if request.method == "GET":
            value = await manager.dispatch("target.environment", {"target": target})
        else:
            fields = {"profile", "expected_target_generation", "expected_target_config_fingerprint"}
            params = await read_console_object(request, fields)
            if params.keys() != fields or any(not isinstance(p, str) or not p for p in params.values()):
                raise RemoteError("invalid_params", "Review the current target binding before selecting a profile")
            value = await perform("target.environment.set", request, {"target": target},
                                  lambda: manager.dispatch("target.environment.set", {"target": target, **params}))
        return console_result(public_target_report(value))

    app.router.add_get("/ui/api/targets/{name}/environment", environment)
    app.router.add_post("/ui/api/targets/{name}/environment", environment)

    binding_fields = {"expected_target_generation", "expected_target_config_fingerprint"}

    def reviewed_binding(params):
        values = {key: params[key] for key in binding_fields if key in params}
        if values and (values.keys() != binding_fields or any(not isinstance(v, str) or not v for v in values.values())):
            raise RemoteError("invalid_params", "Provide both parts of the reviewed target binding")
        return values

    async def connection_test(request):
        if request.query:
            raise RemoteError("invalid_params", "Connection tests do not accept query parameters")
        target = console_name(request.match_info["name"])
        expected = reviewed_binding(await read_console_object(request, binding_fields))
        return public_console_result(await manager.dispatch("target.check", {"target": target, **expected}))

    async def inspection(request):
        if request.query:
            raise RemoteError("invalid_params", "Inspection endpoints do not accept query parameters")
        if request.method == "POST":
            params = await read_console_object(request, {"request_id"} | binding_fields)
            value = await manager.dispatch("target.inspect.start", {"target": console_name(request.match_info["name"]),
                                           "request_id": console_name(params.get("request_id"), task=True), **reviewed_binding(params)})
        else:
            if "request_id" in request.match_info:
                from .inspection_runs import inspection_run_id
                id = inspection_run_id(console_name(request.match_info["name"]), console_name(request.match_info["request_id"], task=True))
            else:
                id = console_name(request.match_info["id"], task=True)
            value = await manager.dispatch("target.inspect.get", {"id": id})
        fields = ("id", "target", "request_id", "target_generation", "target_config_fingerprint",
                  "binding_current", "state", "elapsed_ms", "reason")
        public = {k: value[k] for k in fields if k in value}
        public["stages"] = [{k: row[k] for k in ("name", "state", "elapsed_ms") if k in row}
                            for row in value.get("stages", [])]
        if isinstance(value.get("error"), dict):
            public["error"] = {k: value["error"][k] for k in ("code", "message") if k in value["error"]}
        if isinstance(value.get("result"), dict):
            public["result"] = public_target_report(value["result"])
        return console_result(public)

    app.router.add_post("/ui/api/targets/{name}/connection-test", connection_test)
    app.router.add_post("/ui/api/targets/{name}/inspections", inspection)
    app.router.add_get("/ui/api/inspections/{id}", inspection)
    app.router.add_get("/ui/api/targets/{name}/inspections/requests/{request_id}", inspection)

    async def helper(request):
        target = console_name(request.match_info["name"])
        action = request.match_info["action"]
        allowed = {"expected_revision", "expected_target_generation"} if action == "install" else {"job_ids", "apply", "expected_plan"}
        params = await read_console_object(request, allowed)
        if action == "install" and any(not isinstance(v, str) or not v for v in params.values()):
            raise RemoteError("invalid_argument", "Provide a valid device generation and configuration revision")
        if action == "cleanup":
            if not isinstance(params.get("apply", False), bool):
                raise RemoteError("invalid_params", "apply must be a boolean")
            ids = params.get("job_ids")
            if (not isinstance(ids, list) or not 1 <= len(ids) <= 100
                    or any(not isinstance(item, str) for item in ids)):
                raise RemoteError("invalid_params", "Select 1 to 100 managed job IDs")
            for job_id in ids:
                console_name(job_id, task=True)
            if params.get("apply") and not isinstance(params.get("expected_plan"), str):
                raise RemoteError("cleanup_conflict", "Preview cleanup before applying its exact plan")
        params["target"] = target
        method = "job.install" if action == "install" else "job.cleanup"
        value = await perform("helper." + action, request, params, lambda: manager.dispatch(method, params))
        return public_console_result(value)

    async def helper_storage(request):
        installing = request.match_info.get("action") == "install"
        allowed = {"expected_revision", "expected_target_generation"} | (
            {"plan_id", "path", "confirmed"} if installing else {"paths"})
        params = await read_console_object(request, allowed)
        params["target"] = console_name(request.match_info["name"])
        method = "job.storage.install" if installing else "job.storage"
        return public_console_result(await perform(method, request, params, lambda: manager.dispatch(method, params)))

    async def terminal(request):
        from .terminal_evidence import FIELDS
        action = request.match_info["action"]
        params = await read_console_object(request, FIELDS[action], limit=16384)
        return public_console_result(await manager.dispatch("terminal." + action, params))

    async def extensions(request):
        action = request.match_info["action"]
        allowed = {"list": set(), "run": {"action", "input", "context", "request_id", "sha256"},
                   "get": {"request_id", "wait"}, "cancel": {"request_id"}, "history": {"limit"}}
        params = await read_console_object(request, allowed[action], limit=256 * 1024)
        method = "extension." + action
        if action == "run" and not params.get("sha256"):
            raise RemoteError("invalid_params", "Select the reviewed extension version")
        if action in {"run", "cancel"}:
            return public_console_result(await perform(
                method, request, params, lambda: manager.dispatch(method, params)))
        return public_console_result(await manager.dispatch(method, params))

    async def workbench(request):
        action = request.match_info["action"]
        if action == "recent":
            from .workbench import recent
            await read_console_object(request, set(), limit=16384)
            return public_console_result({"groups": recent(manager)})
        fields = {"ids", "review_only"} if action == "draft" else {"run_id", "baseline"}
        params = await read_console_object(request, fields, limit=16384)
        return public_console_result(await manager.dispatch("workbench." + action, params))

    async def activities(request):
        if set(request.query) - {*ACTIVITY_FILTERS, "since", "until", "offset", "limit", "grouped"}:
            raise RemoteError("invalid_params", "Unsupported activity search parameter")
        filters = {key: request.query[key] for key in ACTIVITY_FILTERS if key in request.query}
        if "grouped" in request.query:
            filters["grouped"] = bool(console_number(request.query, "grouped", 0, 0, 1))
        for key in ("since", "until"):
            if key in request.query:
                filters[key] = console_number(request.query, key, 0, 0, 2**53 - 1)
        return public_console_result(manager.activity_page(**filters, offset=console_number(request.query, "offset", 0, 0, 2**53 - 1),
                        limit=console_number(request.query, "limit", 25, 1, 100)))

    async def session_page(request):
        if set(request.query) - {"query", "offset", "limit"}:
            raise RemoteError("invalid_params", "Unsupported session list parameter")
        return public_console_result(manager.session_page(query=request.query.get("query", ""),
            offset=console_number(request.query, "offset", 0, 0, 2**53 - 1),
            limit=console_number(request.query, "limit", 25, 1, 100)))

    async def session_get(request):
        if request.query:
            raise RemoteError("invalid_params", "Session details do not accept query parameters")
        return public_console_result(await resolve_value(manager.session_get(console_name(request.match_info["id"], task=True))))

    async def report_view(request):
        tab = controller(request)
        data = await read_console_object(request, {"id", "peer_id", "revision"}, limit=1024)

        def active(field):
            value = data.get(field)
            sid = console_name(value, task=True) if value is not None else None
            return sid if sid in manager.sessions else None

        manager.terminal_views.report(tab, active("id"), data.get("revision"), active("peer_id"))
        return public_console_result({"ok": True})

    async def observe(request):
        if set(request.query) - {"offset", "after_event", "wait", "limit"}:
            raise RemoteError("invalid_params", "Unsupported observation parameter")
        id = console_name(request.match_info["id"], task=True)
        try:
            wait = float(request.query.get("wait", "0"))
        except ValueError:
            raise RemoteError("invalid_timeout", "Use 0..20 seconds for the observation wait") from None
        observation = manager.session_observe(id, offset=console_number(request.query, "offset", 0, 0, 2**53 - 1),
            after_event=console_number(request.query, "after_event", 0, 0, 2**53 - 1), wait=wait,
            limit=console_number(request.query, "limit", 65536, 1, 262144))
        if wait > 0:
            # aiohttp keeps ordinary request handlers alive on disconnect so a
            # lost mutation response cannot cancel its work. Only this read
            # should stop when the browser aborts a previous observation.
            task = asyncio.create_task(observation)
            try:
                while not task.done():
                    transport = request.transport
                    if transport is None or transport.is_closing():
                        raise asyncio.CancelledError
                    await asyncio.wait({task}, timeout=0.25)
                value = task.result()
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
        else:
            value = await observation
        return public_console_result(project_observation(id, request.headers.get("X-RMG-Controller"), value))

    def project_observation(id, tab, value):
        owner = owners.get(id)
        session = manager.sessions.get(id)
        value["session"]["owned_by_requester"] = bool(owner and owner[0] == tab and session and session.token == owner[1])
        value["session"].setdefault("input_generation", 0)
        value["session"]["idle_claimable"] = bool(session and not session.lock.locked()
                                                   and manager.collaboration.idle_claimable(session, value["session"]))
        pending = getattr(session, "deferred_claim", None)
        if pending and pending["controller"] == "developer:" + (tab or ""):
            value["session"]["queued_request"] = pending["request_id"]
        output = value["output"]
        output["command_frames"] = manager.collaboration.command_frames(id, output)
        return value

    input_fields = {"request_id", "data", "expected_control_changed_at", "grid",
                    "claim_if_idle", "expected_cursor", "expected_input_generation"}

    async def direct_input(request):
        id = console_name(request.match_info["id"], task=True)
        if request.query:
            raise RemoteError("invalid_params", "Direct terminal input does not accept query parameters")
        if request.method == "GET":
            return public_console_result(manager.collaboration.input_receipt(id, console_name(request.match_info["request_id"], task=True)))
        identity = controller(request)
        params = await read_console_object(request, input_fields)
        return public_console_result(await deliver_input(id, identity, params))

    async def deliver_input(id, identity, params, *, live=False):
        request_id = console_name(params.get("request_id"), task=True)
        owner = owners.get(id)
        auto = params.get("claim_if_idle", False)
        if type(auto) is not bool or (not auto and {"expected_cursor", "expected_input_generation"} & params.keys()):
            raise RemoteError("invalid_params", "Choose manual input or idle takeover", {"business_input": "not_sent"})
        options = {}
        if auto:
            def grant(token, epoch):
                owners[id] = (identity, token, epoch)

            options = {"idle_controller": "developer:" + identity, "grant": grant,
                       "expected_cursor": params.get("expected_cursor"),
                       "expected_input_generation": params.get("expected_input_generation")}
        elif not owner or owner[0] != identity:
            raise RemoteError("control_required", "This tab must claim the terminal before typing", {"business_input": "not_sent"})
        try:
            value = await manager.collaboration.direct_input(id, None if auto else owner[1], request_id, params.get("data"),
                                                            params.get("expected_control_changed_at"), live=live,
                                                            grid=params.get("grid"), **options)
        except RemoteError as exc:
            # Dispatch uncertainty is a durable receipt, never a preflight rejection.
            raise RemoteError(exc.code, exc.message, {"business_input": "not_sent", **exc.details}) from exc
        return value

    if streams is not None:
        streams.install(app, controller, project_observation, deliver_input, input_fields)

    async def claim(id, identity, force, **review):
        if review:
            result = await manager.session_takeover(id, force, "developer:" + identity, **review)
        else:
            result = await manager.session_claim(id, force=force, controller="developer:" + identity, lease_seconds=30)
        token = result.pop("control_token", None)
        if not isinstance(token, str) or not token:
            raise RemoteError("control_required", "Terminal ownership could not be confirmed",
                              {"interrupt": result["interrupt"]} if "interrupt" in result else None)
        owners[id] = (identity, token, result.get("control_changed_at"))
        return result

    async def reviewed_claim(id, identity, params):
        request_id = console_name(params.get("request_id"), task=True)
        interrupt = params.get("interrupt", False)
        if type(interrupt) is not bool or (interrupt and "expected_operation_id" not in params):
            raise RemoteError("invalid_params", "An interrupt requires the reviewed foreground command ID or null")
        reviewed = {"expected_control_changed_at": params.get("expected_control_changed_at"), "interrupt": interrupt,
                    "expected_operation_id": params.get("expected_operation_id"),
                    "expected_input_generation": params.get("expected_input_generation")}
        force = params.get("force", False)
        after = params.get("after_command", False)
        cancel = params.get("cancel_queued")
        if (type(after) is not bool or (after and (interrupt or not force))
                or ("cancel_queued" in params and (not after or not isinstance(cancel, str)))):
            raise RemoteError("invalid_params", "Choose to wait for the reviewed command or interrupt it")
        key = (id, identity, request_id)
        arguments = (force, reviewed, after, cancel)

        async def apply():
            from .session_access import check_channel

            check_channel(id)
            if not after:
                return await claim(id, identity, force, **reviewed)

            def grant(token, epoch):
                owners[id] = (identity, token, epoch)

            return manager.shared_terminal.queue_claim(
                id, "developer:" + identity, reviewed["expected_control_changed_at"], reviewed["expected_operation_id"],
                reviewed["expected_input_generation"], request_id, grant, cancel)

        previous = claim_requests.get(key)
        if previous:
            if previous[0] != arguments:
                raise RemoteError("request_conflict", "This takeover request ID already identifies another terminal state")
            task = previous[1]
        else:
            # The request and its epoch are bound before awaiting any terminal
            # work. Even a lost HTTP reply never replays Ctrl+C.
            manager.live_session(id)
            task = manager.launch(apply())
            claim_requests[key] = (arguments, task)
        result = await asyncio.shield(task)
        current = manager.session_get(id)
        owner = owners.get(id)
        if after:
            pending = getattr(manager.sessions.get(id), "deferred_claim", None)
            still_queued = pending and (pending["controller"], pending["request_id"]) == ("developer:" + identity, request_id)
            if (current["state"] == "open" and current.get("control_changed_at") == reviewed["expected_control_changed_at"]
                    and (still_queued if result["queued"] else not pending)):
                return result
            raise RemoteError("control_changed", "Refresh the terminal to check who now has control")
        if (current["state"] != "open" or current.get("control_changed_at") != result.get("control_changed_at")
                or not owner or owner[0] != identity or owner[2] != result.get("control_changed_at")):
            raise RemoteError("control_changed", "Takeover was recorded; refresh the current terminal ownership",
                              {"interrupt": result["interrupt"]} if "interrupt" in result else None)
        return {**current, "owned_by_requester": True,
                **({"interrupt": result["interrupt"]} if "interrupt" in result else {})}

    def open_request_key(identity, request_id):
        return "console-open-" + hashlib.sha256(f"{identity}\0{request_id}".encode()).hexdigest()[:40]

    def open_result(record, *, include_session=True):
        if record.get("error"):
            error = record["error"]
            details = dict(error.get("details", {}))
            # Earlier managers saved authentication refusals without an opening outcome.
            if (not record.get("session_id") and error["code"] in {"authentication_failed", "host_key_untrusted"}
                    and details.get("outcome") != "unknown"
                    and details.get("diagnostic", {}).get("business_input", "not_sent") == "not_sent"):
                details.setdefault("open_outcome", "not_started")
            raise RemoteError(error["code"], error["message"], details)
        receipt = {"request_id": record["request_id"], "open_request_id": record["id"],
                   "request_state": record.get("state", "unknown")}
        if record.get("session_id"):
            session = manager.session_get(record["session_id"]) if include_session else {"id": record["session_id"]}
            return {**session, **receipt, "outcome": "existing_session"}
        return {**receipt, "state": "unknown", "outcome": "unknown",
                "advice": "Inspect existing sessions before opening a new request; this request was not replayed"}

    async def open_receipt(request):
        if request.query:
            raise RemoteError("invalid_params", "Opening receipt lookup does not accept query parameters")
        if locator := request.match_info.get("locator"):
            if not re.fullmatch(r"console-open-[a-f0-9]{40}", locator):
                raise RemoteError("not_found", "Opening receipt not found")
            record = manager.store.get(locator)
            if record.get("kind") != "console_open_request":
                raise RemoteError("not_found", "Opening receipt not found")
            return public_console_result(open_result(record, include_session=False))
        request_id = console_name(request.match_info["request_id"], task=True)
        return public_console_result(open_result(manager.store.get(open_request_key(controller(request), request_id))))

    async def input_receipt(request):
        if request.query:
            raise RemoteError("invalid_params", "Input receipt lookup does not accept query parameters")
        id = console_name(request.match_info["id"], task=True)
        request_id = console_name(request.match_info["request_id"], task=True)
        return public_console_result(manager.session_step_get(id, request_id))

    async def command_receipt(request):
        if request.query:
            raise RemoteError("invalid_params", "Command lookup does not accept query parameters")
        sid = console_name(request.match_info["id"], task=True)
        rid = console_name(request.match_info["request_id"], task=True)
        return public_console_result(manager.collaboration.shell_receipt(manager.session_exec_get(sid, rid)))

    async def prepare_receipt(request):
        if request.query:
            raise RemoteError("invalid_params", "Preparation receipt lookup does not accept query parameters")
        id = console_name(request.match_info["id"], task=True)
        request_id = console_name(request.match_info["request_id"], task=True)
        return public_console_result(await resolve_value(manager.session_prepare_get(id, request_id)))

    async def open_session(request):
        identity = controller(request)
        testing = "name" in request.match_info
        binding_fields = {"expected_target_generation", "expected_target_config_fingerprint"}
        allowed = {"target", "request_id"} | binding_fields
        params = await read_console_object(request, allowed if testing else allowed | {"profile", "command", "shared", "new"})
        if "new" in params and (type(params["new"]) is not bool or params.get("shared") is not True):
            raise RemoteError("invalid_params", "Only shared terminals accept a new-tab flag",
                              {"open_outcome": "not_started"})
        request_id = console_name(params.pop("request_id", None), task=True)
        console_name(params.get("target"))
        if testing:
            params["profile"] = console_name(request.match_info["name"])
        if "command" in params and (not isinstance(params["command"], str) or len(params["command"]) > 65536):
            raise RemoteError("invalid_params", "The opening command must be text of at most 65536 characters")
        if "profile" in params:
            console_name(params["profile"])

        identifier = open_request_key(identity, request_id)
        fingerprint = hashlib.sha256(json.dumps(params, sort_keys=True, separators=(",", ":"),
                                                ensure_ascii=False).encode()).hexdigest()

        async def opening():
            try:
                record = manager.store.get(identifier)
            except RemoteError as exc:
                if exc.code != "not_found":
                    raise
                record = None
            if record:
                if record.get("request_fingerprint") != fingerprint:
                    raise RemoteError("request_conflict", "This opening request ID was already used with different parameters")
                if identifier in open_requests:
                    record = await asyncio.shield(open_requests[identifier])
                return open_result(record)
            # Commit the intent before scheduling or awaiting any remote work.
            record = manager.store.put({"id": identifier, "kind": "console_open_request", "state": "pending",
                "target": params["target"], "request_id": request_id, "request_fingerprint": fingerprint,
                "source": "developer_console", "controller": "developer:" + identity,
                "outcome": "unknown"})

            async def run():
                try:
                    if not all(isinstance(params.get(key), str) and params[key] for key in binding_fields):
                        raise RemoteError("target_binding_changed", "Refresh and select the device before opening",
                                          {"open_outcome": "not_started"})
                    # The initial lease covers a bounded profile entry wait.
                    if params.get("shared") is True:
                        if "profile" in params or "command" in params:
                            raise RemoteError("invalid_params", "Shared terminals cannot start from a profile or initial command",
                                              {"open_outcome": "not_started"})
                        options = {key: value for key, value in params.items() if key != "shared"}
                        opened = await manager.shared_terminal.open_developer(**options, controller="developer:" + identity,
                                                                             lease_seconds=120)
                    else:
                        opened = await manager.session_open(**params, controller="developer:" + identity, lease_seconds=120)
                    id = console_name(opened["id"], task=True)
                    record["session_id"] = id
                    manager.store.put({**record, "state": "running", "phase": "ownership_check"})
                    token = opened.get("control_token")
                    if token:
                        try:
                            await manager.session_heartbeat(id, token, lease_seconds=30)
                        except RemoteError as exc:
                            if exc.code not in {"control_required", "control_expired", "session_disconnected"}:
                                raise
                        else:
                            owners[id] = (identity, token, opened.get("control_changed_at"))
                    return manager.store.put({**record, "state": "succeeded", "session_id": id,
                                              "outcome": "session_opened"})
                except RemoteError as exc:
                    # Transport errors already redact known credentials; never
                    # persist arbitrary Python exception strings or raw input.
                    error = public_record(exc.as_dict())
                    if record.get("session_id"):
                        error["details"] = {**error.get("details", {}), "session_id": record["session_id"]}
                    state = "failed" if error.get("details", {}).get("open_outcome") == "not_started" else "unknown"
                    return manager.store.put({**record, "state": state, "error": error})
                except asyncio.CancelledError:
                    manager.store.put({**record, "state": "unknown", "reason": "local_observation_stopped"})
                    raise
                except Exception:
                    return manager.store.put({**record, "state": "unknown", "error": {
                        "code": "session_open_failed", "message": "Session opening failed; inspect the local manager"}})

            task = manager.launch(run()) if hasattr(manager, "launch") else asyncio.create_task(run())
            open_requests[identifier] = task
            task.add_done_callback(lambda completed: open_requests.pop(identifier, None))
            return open_result(await asyncio.shield(task))

        value = await perform("profile.test" if testing else "session.open", request,
                              {**params, "request_id": request_id}, opening)
        return public_console_result(value)

    session_fields = {
        "claim": {"force", "request_id", "expected_control_changed_at", "interrupt",
                  "expected_operation_id", "expected_input_generation", "after_command", "cancel_queued"},
        "heartbeat": set(), "release": {"abandon", "next_agent", "smart", "confirmation"},
        "shell-enable": {"confirm_posix"}, "prepare": {"request_id", "tools"}, "prepare-resume": {"request_id"},
        "exec": {"command", "request_id"},
        "write": {"data", "request_id", "pattern", "timeout", "regex", "newline", "sensitive"},
        "interrupt": {"request_id"}, "leave": set(), "close": set(), "resize": {"cols", "rows"},
    }

    async def session_action(request):
        identity = controller(request)
        id = console_name(request.match_info["id"], task=True)
        action = request.match_info["action"]
        allowed = session_fields[action] if action == "claim" else session_fields[action] | {"expected_control_changed_at"}
        params = await read_console_object(request, allowed)
        return public_console_result(await control_session(id, identity, action, params, request))

    async def control_session(id, identity, action, params, request=None):
        params = {**params, "id": id}
        if action == "claim":
            if not isinstance(params.get("force", False), bool):
                raise RemoteError("invalid_params", "force must be a boolean")
            if set(params) - {"id", "force"}:
                value = await perform("session.claim", request, params, lambda: reviewed_claim(id, identity, params))
            else:
                value = await perform("session.claim", request, params, lambda: claim(id, identity, params.get("force", False)))
            return value
        owner = owners.get(id)
        if not owner or owner[0] != identity:
            raise RemoteError("control_required", "This tab must claim the session before controlling it",
                              {"business_input": "not_sent"})
        if (action == "exec" or "next_agent" in params) and "expected_control_changed_at" not in params:
            raise RemoteError("control_changed", "Refresh the terminal before choosing a conversation")
        if action == "release" and (type(params.get("smart", False)) is not bool or
                ("confirmation" in params and (not params.get("smart") or not isinstance(params["confirmation"], str)))
                or params.get("smart") and ("expected_control_changed_at" not in params or params.get("abandon"))):
            raise RemoteError("invalid_params", "Review current control before returning it")
        if "expected_control_changed_at" in params:
            expected = params.pop("expected_control_changed_at")
            if type(expected) not in (int, float) or expected != owner[2]:
                raise RemoteError("control_changed", "Control changed before this action; refresh terminal ownership",
                                  {"business_input": "not_sent"})
        # Bind the epoch and token together before yielding. Reacquiring
        # even in the same tab revokes this captured token; the core checks
        # it under the session lock before sending input/changing control.
        token = owner[1]
        # The authoritative core lease detects takeover and expiry even
        # when this browser's server-side entry has not yet been removed.
        await manager.session_heartbeat(id, token, lease_seconds=30)

        async def execute():
            if action == "heartbeat":
                return await resolve_value(manager.session_get(id))
            if action == "shell-enable":
                if params.get("confirm_posix") is not True:
                    raise RemoteError("shell_confirmation_required", "Confirm the current prompt is a POSIX shell")
                return await manager.session_shell_enable(id, token, confirm_posix=True)
            if action in {"prepare", "prepare-resume"}:
                request_id = console_name(params.get("request_id"), task=True)
                if action == "prepare-resume":
                    receipt = manager.session_prepare_get(id, request_id)
                    if receipt.get("resume_action", {}).get("method") != "session.prepare":
                        raise RemoteError("preparation_not_resumable", "Refresh the original preparation receipt")
                    tools = list(receipt["tools"])
                else:
                    tools = params.get("tools")
                if not isinstance(tools, list):
                    raise RemoteError("invalid_params", "Select tools to prepare in this session")
                return await manager.session_prepare(id=id, tools=tools, control_token=token, request_id=request_id)
            if action == "release":
                if not isinstance(params.get("abandon", False), bool):
                    raise RemoteError("invalid_params", "abandon must be a boolean")
                destination = {}
                if "next_agent" in params:
                    if not isinstance(params["next_agent"], str) or not re.fullmatch("[0-9a-f]{8}", params["next_agent"]):
                        raise RemoteError("invalid_params", "Choose a pending conversation request")
                    destination["next_agent"] = params["next_agent"]
                if params.get("smart"):
                    destination.update(smart=True, confirmation=params.get("confirmation"),
                                       expected_control_changed_at=owner[2])
                value = await manager.session_release(id, token, resume=not params.get("abandon", False), **destination)
                if value.get("released") and owners.get(id) == owner:
                    owners.pop(id, None)
                return value
            if action == "exec":
                from .agent_intents import _sensitive
                from .terminal_output import private_text
                request_id = console_name(params.get("request_id"), task=True)
                command = params.get("command")
                if not isinstance(command, str) or not command.strip() or _sensitive(command) or private_text(command):
                    raise RemoteError("invalid_command", "请使用普通命令。口令等内容请用受保护的输入。",
                                      {"business_input": "not_sent"})
                record = await manager.session_exec(id, command, token, request_id, timeout=10)
                return manager.collaboration.shell_receipt(record)
            if action == "write":
                request_id = console_name(params.get("request_id"), task=True)
                if not isinstance(params.get("data"), str):
                    raise RemoteError("invalid_params", "Input data must be text")
                for flag in ("newline", "sensitive", "regex"):
                    if flag in params and not isinstance(params[flag], bool):
                        raise RemoteError("invalid_params", f"{flag} must be a boolean")
                pattern = params.get("pattern")
                observing = isinstance(pattern, str) and bool(pattern)
                if pattern is not None and not isinstance(pattern, str):
                    raise RemoteError("invalid_params", "The observation pattern must be text")
                timeout = params.get("timeout", 15)
                if observing and (type(timeout) not in (int, float) or not 0 <= timeout <= 20):
                    raise RemoteError("invalid_timeout", "Console observation must be 0..20 seconds; read output for longer waits")
                try:
                    if not observing:
                        return await manager.session_write(
                            id, params["data"], token, request_id=request_id,
                            newline=params.get("newline", True), sensitive=params.get("sensitive", False))
                    return await manager.session_step(
                        id, params["data"], token, request_id,
                        pattern=pattern, timeout=timeout, regex=params.get("regex", False),
                        newline=params.get("newline", True), sensitive=params.get("sensitive", False))
                except asyncio.CancelledError:
                    # A force takeover stops the old observer, not the HTTP
                    # server or the remote command. Return its durable unknown
                    # result so the previous tab does not invite a blind retry.
                    current = asyncio.current_task()
                    if current and current.cancelling():
                        raise
                    return manager.session_step_get(id, request_id)
            if action == "interrupt":
                request_id = console_name(params.get("request_id"), task=True)
                key = (id, request_id)
                previous = input_requests.get(key)
                if previous:
                    return previous
                # Record uncertainty before attempting input. A lost reply
                # must never replay Ctrl-C into a different foreground app.
                input_requests[key] = {"id": id, "request_id": request_id, "outcome": "unknown"}
                value = await manager.session_interrupt(id, token, request_id=request_id)
                input_requests[key] = value
                return value
            if action == "resize":
                if any(type(params.get(field)) is not int for field in ("cols", "rows")):
                    raise RemoteError("invalid_params", "Terminal dimensions must be integers")
                return await manager.session_resize(id, token, params["cols"], params["rows"])
            value = await getattr(manager, "session_" + action)(id, token)
            if action == "close" and owners.get(id) == owner:
                owners.pop(id, None)
            return value

        return await perform("session." + action, request, params, execute)

    editor_channels = None
    if local:
        from .editor_channel import EditorChannels

        def detach(id, identity):
            session = manager.sessions.get(id)
            pending = getattr(session, "deferred_claim", None)
            if pending and pending["controller"] == "developer:" + identity:
                session.deferred_claim = None
                session.changed.set()
            owner = owners.get(id)
            if owner and owner[0] == identity:
                # Stop renewing. The normal lease protects the developer's
                # unsubmitted input. Closing a window must never return it.
                owners.pop(id, None)
            for key in [key for key in claim_requests if key[:2] == (id, identity)]:
                claim_requests.pop(key, None)

        editor_channels = EditorChannels(manager, project_observation, deliver_input, input_fields, control_session,
                                         session_fields, detach, audit)
        editor_channels.install(app, editor_token)

    async def workflow(request):
        from .workflows import WORKFLOW_ACTIONS
        action = request.match_info["action"]
        spec = WORKFLOW_ACTIONS.get(action)
        if spec is None:
            raise web.HTTPNotFound()
        limit = 2 * 1024 * 1024 if action in {"import", "import-preview", "save"} else 262144
        params = await read_console_object(request, set(spec.required + spec.optional), limit=limit)
        method = "workflow." + action
        if spec.read_only:
            value = await manager.dispatch(method, params)
        else:
            value = await perform(method, request, params, lambda: manager.dispatch(method, params))
        public = _admin_public(value)
        # These maps have user-chosen role and step keys. Their values are
        # validated bindings, paths, generations or script digests.
        for field in ("bindings", "binding_generations", "expected_target_generations", "script_sha256", "run_settings"):
            if field in value:
                public[field] = value[field]
        if action == "run-config":
            # A path descriptor's value is a path, not a credential value.
            public.update(fields=value["fields"], missing_paths=value["missing_paths"])
        if action == "runs":
            for original, item in zip(value["runs"], public["runs"], strict=True):
                if "bindings" in original:
                    item["bindings"] = original["bindings"]
        return web.json_response({"ok": True, "result": public})

    async def agent_connections(request):
        from . import agent_integrations

        if request.query:
            raise RemoteError("invalid_params", "Agent connections do not accept query parameters")
        home = manager.config.home
        if request.method == "POST":
            action = request.match_info["action"]
            params = await read_console_object(request, {"host", "skill_dir"}, limit=8192)
            host = params.get("host")
            if not isinstance(host, str) or (host not in agent_integrations.HOSTS and host != "custom"
                                            and not re.fullmatch(r"custom-[a-f0-9]{20}", host)):
                raise RemoteError("invalid_params", "Choose an Agent or a custom Skill directory")
            options = {}
            if host == "custom":
                if action not in {"connect", "preview"} or not isinstance(params.get("skill_dir"), str):
                    raise RemoteError("invalid_params", "A custom Skill installation requires its parent directory")
                if action == "preview":
                    return console_result(await asyncio.to_thread(agent_integrations.preview, home, params["skill_dir"]))
                parent = await asyncio.to_thread(agent_integrations.validate_skill_dir, params["skill_dir"], home=home)
                options["skill_dir"] = parent
            elif "skill_dir" in params or action == "preview":
                raise RemoteError("invalid_params", "Choose the custom Skill option to provide a directory")
            handler = agent_integrations.connect if action == "connect" else agent_integrations.disconnect
            await perform("agent." + action, request, {"name": host}, lambda: asyncio.to_thread(handler, home, host, **options))
        status, guide = await asyncio.gather(
            asyncio.to_thread(agent_integrations.status, home),
            asyncio.to_thread(agent_integrations.instructions, home),
        )
        return console_result({
            "home": status["home"],
            "environment": status["environment"],
            "agents": status["hosts"],
            "instructions": guide["prompt"],
            "mcp_config": guide["mcp_config"],
            "compact_mcp_config": guide["compact_mcp_config"],
        })

    async def device_packages(request):
        action = request.match_info["action"]
        fields = {
            "export": {"names"},
            "preview": {"package", "renames", "skip"},
            "import": {"package", "renames", "skip", "plan_id", "request_id"},
        }
        if request.query:
            raise RemoteError("invalid_params", "Device package actions do not accept query parameters")
        params = await read_console_object(request, fields[action], limit=2 * 1024 * 1024 + 131072)
        async def call():
            return await manager.dispatch("console.call", {"action": "device_package." + action, "params": params})
        if action == "import":
            value = await perform("device_package.import", request, {}, call)
        else:
            value = await call()
        return console_result(value)

    app.router.add_post("/ui/api/workflows/{action}", workflow)
    app.router.add_post("/ui/api/device-packages/{action:export|preview|import}", device_packages)
    app.router.add_get("/ui/api/agent-integrations", agent_connections)
    app.router.add_post("/ui/api/agent-integrations/{action:connect|disconnect|preview}", agent_connections)
    app.router.add_get("/ui/api/admin", administration)
    if local:
        app.router.add_post("/ui/api/device-groups/view", group_view)
    app.router.add_post("/ui/api/admin/{action}", administration)
    app.router.add_post("/ui/api/targets/{name}/helper/{action:install|cleanup}", helper)
    app.router.add_post("/ui/api/targets/{name}/helper/storage", helper_storage)
    app.router.add_post("/ui/api/targets/{name}/helper/storage/{action:install}", helper_storage)
    app.router.add_get("/ui/api/sessions", session_page)
    app.router.add_post("/ui/api/sessions/view", report_view)
    app.router.add_get("/ui/api/activities", activities)
    app.router.add_post("/ui/api/terminal/{action:blocks|output|compare|context|timeline|mark|guide}", terminal)
    app.router.add_post("/ui/api/extensions/{action:list|run|get|cancel|history}", extensions)
    app.router.add_post("/ui/api/workbench/{action:draft|report|recent}", workbench)
    app.router.add_get("/ui/api/sessions/{id}", session_get)
    app.router.add_get("/ui/api/sessions/{id}/observe", observe)
    app.router.add_get("/ui/api/sessions/{id}/inputs/{request_id}", direct_input)
    app.router.add_post("/ui/api/sessions/{id}/input", direct_input)
    app.router.add_get("/ui/api/sessions/open/requests/{request_id}", open_receipt)
    app.router.add_get("/ui/api/sessions/open/receipts/{locator}", open_receipt)
    app.router.add_get("/ui/api/sessions/{id}/commands/{request_id}", command_receipt)
    app.router.add_get("/ui/api/sessions/{id}/steps/{request_id}", input_receipt)
    app.router.add_get("/ui/api/sessions/{id}/preparations/{request_id}", prepare_receipt)
    app.router.add_post("/ui/api/sessions/open", open_session)
    app.router.add_post("/ui/api/sessions/{id}/{action:claim|heartbeat|release|write|exec|interrupt|leave|close|resize|shell-enable|prepare|prepare-resume}", session_action)
    app.router.add_post("/ui/api/profiles/{name}/test", open_session)
    return editor_channels

"""A local, separately authenticated developer console for the manager."""
from __future__ import annotations

import asyncio
import base64
import codecs
import hmac
import inspect
import json
import os
import platform
import re
import secrets
from importlib.resources import files

from aiohttp import web

from .errors import RemoteError
from .runtime import command_prefix
from .target_environment import IDENTITY_FIELDS


_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
}
_PRIVATE_KEYS = {
    "token", "ui_token", "control_token", "password", "password_env", "secret", "secrets",
    "private_key", "client_keys", "passphrase", "passphrase_env", "authorization", "data_base64",
    "env", "environment", "credential", "credentials",
}
_PRIVATE_KEY = re.compile(r"token|password|passphrase|secret|authorization|api[_-]?key|private[_-]?key", re.I)


def _public(value):
    """Never deliver control credentials or an alternate raw log encoding to the browser."""
    if isinstance(value, dict):
        return {key: _public(item) for key, item in value.items()
                if key.lower() not in _PRIVATE_KEYS and not _PRIVATE_KEY.search(key)}
    if isinstance(value, (list, tuple)):
        return [_public(item) for item in value]
    return value


def _public_target_report(report):
    public = _public(report)
    identity = report.get("environment")
    if isinstance(identity, dict):
        # Only the typed target identity belongs here. Other "environment" objects
        # (for example an operation's environment variables) stay private.
        fields = ("profile", "declared_profile", "protocol", "checked_at", "conflict")
        identity_view = {k: identity[k] for k in fields if k in identity and
                         isinstance(identity[k], (str, float, int, type(None)))}
        conflicts = identity.get("conflicting_fields")
        if isinstance(conflicts, list):
            identity_view["conflicting_fields"] = [key for key in conflicts if key in IDENTITY_FIELDS]
        for key in IDENTITY_FIELDS:
            field = identity.get(key)
            if isinstance(field, dict):
                identity_view[key] = {k: field[k] for k in ("value", "source")
                                      if k in field and isinstance(field[k], (str, type(None)))}
                if type(field.get("observed_at")) in (float, int):
                    identity_view[key]["observed_at"] = field["observed_at"]
                if key == "os_family" and isinstance(field.get("value"), list):
                    identity_view[key]["value"] = [name for name in field["value"] if isinstance(name, str)]
        public["environment"] = identity_view
    return public


async def _resolve(value):
    return await value if inspect.isawaitable(value) else value


def _name(value, *, task=False):
    pattern = r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}" if task else r"[\w.-]{1,128}"
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise RemoteError("invalid_name", "A valid task, operation or target identifier is required")
    return value


def _number(query, name, default, lower, upper):
    value = query.get(name, str(default))
    if not re.fullmatch(r"[0-9]{1,18}", value) or not lower <= int(value) <= upper:
        raise RemoteError("invalid_range", f"{name} must be between {lower} and {upper}")
    return int(value)


def install_dashboard(app, manager, ui_token, status_provider):
    """Install a bounded UI API. The token must differ from the daemon's RPC token.

    status_provider may be synchronous or asynchronous. It returns server status;
    only display fields are forwarded. No overview call probes a remote target.
    """
    if not isinstance(ui_token, str) or len(ui_token) < 32:
        raise ValueError("A dedicated random dashboard token of at least 32 characters is required")

    @web.middleware
    async def boundary(request, handler):
        if request.path != "/ui" and not request.path.startswith("/ui/"):
            return await handler(request)
        try:
            address = request.transport.get_extra_info("sockname") if request.transport else None
            host = f"127.0.0.1:{address[1]}" if address else None
            origin = f"http://{host}"
            supplied_origin = request.headers.get("Origin")
            if (not host or request.headers.get("Host") != host
                    or (supplied_origin is not None and supplied_origin != origin)
                    or (request.method not in ("GET", "HEAD") and supplied_origin != origin)):
                raise web.HTTPForbidden(text="Local same-origin access is required")
            if request.path.startswith("/ui/api/"):
                supplied = request.headers.get("Authorization", "")
                if not hmac.compare_digest(supplied.encode("utf-8"), ("Bearer " + ui_token).encode("utf-8")):
                    raise web.HTTPUnauthorized(text="Open the dashboard using rmg ui")
            counted = request.path.startswith("/ui/api/") and not (
                request.path == "/ui/api/update" or request.path.startswith("/ui/api/update/"))
            # A browser can keep an idle, bounded session observation pending.
            # It is eligible during maintenance and must not postpone shutdown.
            counted &= not (request.method == "GET" and request.path.startswith("/ui/api/sessions/")
                            and request.path.endswith("/observe"))
            observing = request.method == "GET" and (request.path in {
                "/ui/api/overview", "/ui/api/admin", "/ui/api/sessions", "/ui/api/logs", "/ui/api/activities"}
                or request.path.startswith("/ui/api/sessions/"))
            observing |= request.method == "POST" and request.path == "/ui/api/admin/device_group.list"
            if counted and not observing and getattr(manager, "maintenance", False):
                shutdown = getattr(manager, "update_shutdown", None)
                raise RemoteError("update_in_progress", "The manager is ending current activity for an update",
                                  {"update_id": getattr(shutdown, "id", None)})
            if counted:
                manager.active_requests = getattr(manager, "active_requests", 0) + 1
                tracked_requests = getattr(manager, "request_tasks", None)
                if tracked_requests is not None:
                    tracked_requests.add(asyncio.current_task())
            try:
                response = await handler(request)
            finally:
                if counted:
                    manager.active_requests -= 1
                    if tracked_requests is not None:
                        tracked_requests.discard(asyncio.current_task())
        except RemoteError as exc:
            status = 404 if exc.code in {"not_found", "task_not_found", "unknown_target"} else 400
            response = web.json_response({"ok": False, "error": _public(exc.as_dict())}, status=status)
        except web.HTTPException as exc:
            response = web.json_response({"ok": False, "error": {
                "code": "ui_request_rejected", "message": exc.text,
            }}, status=exc.status)
        except Exception:
            # Remote commands and exception strings may contain credentials.
            response = web.json_response({"ok": False, "error": {
                "code": "internal_error", "message": "Unable to read dashboard state; check the local manager",
            }}, status=500)
        for header, value in _HEADERS.items():
            response.headers.setdefault(header, value)
        return response

    app.middlewares.append(boundary)

    def result(value):
        return web.json_response({"ok": True, "result": _public(value)})

    assets = {name: "application/javascript" for name in (
        "app.js", "help.js", "settings-draft.js", "console.js", "terminal-text.js", "session-transcript.js",
        "xterm.js", "xterm-fit.js", "direct-terminal.js", "testing.js", "workflows.js",
        "workflow-editor.js", "workflow-log.js", "workflow-places.js", "workflow-editor-checklist.js", "files.js", "monitor.js", "environment.js",
        "inspections.js", "device-list.js", "device-groups.js", "device-activities.js",
    )}
    assets.update({name: "text/css" for name in (
        "style.css", "xterm.css", "console-views.css", "workflow-checklist.css", "overview-d.css",
    )})
    assets["index.html"] = "text/html"

    async def static(request):
        name = request.match_info.get("asset", "index.html")
        if name not in assets:
            raise web.HTTPNotFound()
        content = files("remote_mng").joinpath("assets", "dashboard", name).read_bytes()
        headers = {}
        if name == "index.html":
            # xterm's isolated render surface generates geometry styles at runtime.
            nonce = secrets.token_urlsafe(24)
            content = content.replace(b"__RMG_STYLE_NONCE__", nonce.encode("ascii"))
            headers["Content-Security-Policy"] = _HEADERS["Content-Security-Policy"].replace(
                "style-src 'self';", f"style-src 'self' 'nonce-{nonce}';")
        return web.Response(body=content, content_type=assets[name], charset="utf-8", headers=headers)

    async def workflow_authoring(request):
        system = platform.system()
        if system == "Windows":
            system = "Windows PowerShell"
        elif system == "Linux" and os.environ.get("WSL_DISTRO_NAME"):
            system = "WSL " + os.environ["WSL_DISTRO_NAME"]
        guide = files("remote_mng").joinpath("assets", "claude_skill", "remote-mng", "references", "workflows.md")
        return result({"home": str(manager.config.home), "system": system, "argv": command_prefix(), "guide": str(guide)})

    async def overview(request):
        server = await _resolve(status_provider())
        with manager.config.lock:
            config = manager.config.read()
            visible_targets = manager.monitoring.overview_rows(config)
            admin = getattr(getattr(manager, "console", None), "administration", None)
            device_groups = admin.device_groups.snapshot({
                t["name"]: t["target_generation"] for t in visible_targets if t.get("target_generation")
            }) if admin is not None else None
        redact = manager.taskbook.summary_redactor(config.get("targets", {}))
        bindings = [(t["name"], t["target_generation"], t["target_config_fingerprint"])
                    for t in visible_targets if t.get("target_generation")]
        checks = manager.store.latest_target_checks(bindings, compact=True)
        activity = manager.device_activity_counts(bindings)
        for target in visible_targets:
            target["activity"] = activity.get((target["name"], target.get("target_generation")))
            target["inspection"] = checks.get((target["name"], "target_inspection"))
            target["storage"] = checks.get((target["name"], "storage_health"))
            target["details_available"] = bool(target["inspection"] or target["storage"])
        tasks = manager.taskbook.summaries(100, redactor=redact)
        operations = manager.store.operation_records(limit=100)
        sessions = manager.session_summaries(100)
        counts = manager.store.activity_counts()
        workflows = getattr(manager, "workflows", None)
        workflow = workflows.runner.overview_summary() if workflows is not None else None
        record_fields = ("id", "target", "kind", "state", "created_at", "updated_at", "state_label", "progress",
                         "error", "shell", "controller", "control_state", "control_expires_at", "profile",
                         "created_by", "controller_source", "disconnect", "reason", "finished_at", "last_activity_at")
        attention = []
        for target in visible_targets:
            view = (target.get("monitor") or {}).get("summary", {})
            if view.get("needs_attention"):
                attention.append({"target": target["name"], "state": "needs_attention", "device_summary": view,
                                  "observed_at": view.get("last_confirmed_at")})
        groups = manager.taskbook.dashboard_groups(redactor=redact)
        device_attention = len(attention)
        attention.extend({"task_id": item["id"], "target": item.get("target"), "state": item["state"],
                          "message": item.get("title", item["id"]), "observed_at": item.get("updated_at")}
                         for item in groups["attention"])
        public = _public({
            "attention": attention[:100],
            "server": {key: server[key] for key in ("running", "pid", "version", "started_at") if key in server},
            "targets": visible_targets,
            "device_groups": device_groups,
            "tasks": tasks,
            "active_tasks": groups["active"],
            "attention_tasks": groups["attention"],
            "workflow": workflow,
            "operations": [{key: record[key] for key in record_fields if key in record}
                           for record in operations],
            "sessions": [{key: record[key] for key in record_fields if key in record}
                         for record in sessions],
            "audit": manager.store.list("console_audit", limit=100),
            "counts": {"tasks_returned": len(tasks), "active_tasks": groups["active_count"],
                       "attention_tasks": groups["attention_count"], "attention": device_attention + groups["attention_count"], **counts},
            "limits": {"tasks": 100, "operations": 100, "sessions": 100},
            "truncated": {"operations": counts["operations_total"] > 100, "sessions": counts["sessions_total"] > 100},
        })
        for original, target in zip(visible_targets, public["targets"]):
            if original["inspection"] and "environment" in original["inspection"]:
                target["inspection"] = _public_target_report(original["inspection"])
        if device_groups is not None:
            # The mapping keys are validated device names, not credential fields.
            public["device_groups"]["members"] = device_groups["members"]
        return web.json_response({"ok": True, "result": public},
                                 dumps=lambda value: json.dumps(value, ensure_ascii=False, separators=(",", ":")))

    async def task_page(request):
        if set(request.query) - {"query", "state", "offset", "limit"}:
            raise RemoteError("invalid_params", "Unsupported task search parameter")
        return result(manager.taskbook.page(query=request.query.get("query", ""), state=request.query.get("state", "all"),
                                            offset=_number(request.query, "offset", 0, 0, 2**53-1),
                                            limit=_number(request.query, "limit", 50, 1, 200)))

    async def task(request):
        if set(request.query) - {"offset", "limit", "step_id"}:
            raise RemoteError("invalid_params", "Unsupported task detail parameter")
        page = {}
        if "step_id" in request.query:
            page["step_id"] = _name(request.query["step_id"], task=True)
        for key, lower, upper in (("offset", 0, 2**53-1), ("limit", 1, 200)):
            if key in request.query:
                page[key] = _number(request.query, key, lower, lower, upper)
        return result(await _resolve(manager.taskbook.get(_name(request.match_info["id"], task=True), **page)))

    async def observations(request):
        name = _name(request.match_info["name"])
        gen, fingerprint = request.query.get("generation"), request.query.get("fingerprint")
        if not gen or not fingerprint:
            raise RemoteError("invalid_params", "Both reviewed device identifiers are required")
        binding = manager.target_check_binding(name, gen, fingerprint)
        checks = manager.store.latest_target_checks([(name, gen, fingerprint)])
        report = checks.get((name, "target_inspection"))
        return web.json_response({"ok": True, "result": {**binding, "inspection": _public_target_report(report) if report else None,
            "storage": _public(checks.get((name, "storage_health")))}})

    async def task_group(request):
        group = request.match_info["group"]
        offset = _number(request.query, "offset", 0, 0, 2**53 - 1)
        redact = manager.taskbook.summary_redactor(manager.config.read().get("targets", {}))
        groups = manager.taskbook.dashboard_groups(offset=offset, redactor=redact)
        return result({"tasks": groups[group], "offset": offset, "total": groups[group + "_count"]})

    async def task_action(request):
        id = _name(request.match_info["id"], task=True)
        if request.match_info["action"] == "refresh":
            value = manager.taskbook.get(id, refresh=True)
        else:
            value = manager.taskbook.cancel(id)
        return result(await _resolve(value))

    async def check(request):
        value = await manager.dispatch("target.inspect", {"target": _name(request.match_info["name"])})
        return web.json_response({"ok": True, "result": _public_target_report(value)})

    async def health(request):
        params = await update_body(request, {"expected_revision", "expected_target_generation"})
        return result(await manager.dispatch("job.health", {"target": _name(request.match_info["name"]), **params}))

    async def update_body(request, allowed):
        # Update commands accept a small, explicit intent, never executable code or a download URL.
        content = bytearray()
        async for chunk in request.content.iter_chunked(4096):
            content.extend(chunk)
            if len(content) > 4096:
                raise web.HTTPRequestEntityTooLarge(max_size=4096, actual_size=len(content))
        try:
            body = json.loads(content or b"{}")
        except (ValueError, UnicodeDecodeError):
            raise RemoteError("invalid_params", "A JSON update request is required") from None
        if not isinstance(body, dict) or set(body) - allowed:
            raise RemoteError("invalid_params", "Unsupported update parameter")
        return body

    async def update_state(request):
        from . import updates
        if set(request.query) - {"id"}:
            raise RemoteError("invalid_params", "Update status accepts an optional update ID only")
        params = {"home": manager.config.home}
        if "id" in request.query:
            params["update_id"] = _name(request.query["id"], task=True)
        return result(await _resolve(updates.update_status(**params)))

    async def update_check(request):
        from . import updates
        body = await update_body(request, {"repository", "tag"})
        for field in body:
            if not isinstance(body[field], str) or not body[field] or len(body[field]) > 200:
                raise RemoteError("invalid_params", "Repository and tag must be short, nonempty strings")
        return result(await _resolve(updates.check_update(home=manager.config.home, **body)))

    async def update_start(request):
        from . import updates
        body = await update_body(request, {"plan_id"})
        plan_id = _name(body.get("plan_id"), task=True)
        # The updater resolves the recorded, checked plan and repeats readiness checks before stopping anything.
        return result(await _resolve(updates.start_update(home=manager.config.home, plan_id=plan_id)))

    async def update_rollback(request):
        from . import updates
        body = await update_body(request, {"version"})
        version = body.get("version")
        if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
            raise RemoteError("invalid_params", "An explicit previously installed version is required")
        state = await _resolve(updates.update_status(home=manager.config.home))
        previous = state.get("installation", {}).get("previous_version")
        if not previous or version != previous:
            raise RemoteError("rollback_unavailable", "Only the recorded previous compatible version can be selected")
        return result(await _resolve(updates.start_update(home=manager.config.home, rollback=True, version=version)))

    async def update_recover(request):
        from . import updates
        body = await update_body(request, {"update_id"})
        update_id = _name(body.get("update_id"), task=True)
        state = await _resolve(updates.update_status(home=manager.config.home))
        record = next((item for item in state.get("history", []) if item.get("id") == update_id), None)
        pending_id = (state.get("pending_recovery") or {}).get("id")
        from .update_receipts import can_recover
        if record is None or not can_recover(record, pending_id):
            raise RemoteError("recovery_unavailable", "Select a failed or interrupted update with a recorded recovery requirement")
        return result(await _resolve(updates.recover_update(home=manager.config.home, update_id=update_id)))

    async def cleanup(request):
        id = _name(request.match_info["id"], task=True)
        task_record = await _resolve(manager.taskbook.get(id))
        try:
            body = await request.json()
        except (ValueError, TypeError):
            raise RemoteError("invalid_params", "A JSON cleanup request is required") from None
        if (not isinstance(body, dict) or set(body) - {"apply", "expected_plan"}
                or not isinstance(body.get("apply", False), bool)):
            raise RemoteError("invalid_params", "Cleanup accepts apply and expected_plan only")
        target = task_record.get("target")
        steps = list(task_record.get("steps", []))
        while task_record.get("next_offset") is not None:
            task_record = await _resolve(manager.taskbook.get(id, offset=task_record["next_offset"]))
            steps.extend(task_record.get("steps", []))
        ids = sorted({step["resource"]["job_id"] for step in steps
                      if step.get("method") == "job.start" and not step.get("error")
                      and step.get("resource", {}).get("kind") == "job"
                      and step["resource"].get("target") == target and step["resource"].get("job_id")})
        if not ids:
            raise RemoteError("cleanup_unavailable", "This task has no accepted managed jobs to clean")
        return result(await manager.dispatch("job.cleanup", {
            "target": target, "job_ids": ids, "apply": body.get("apply", False),
            "expected_plan": body.get("expected_plan"),
        }))

    async def logs(request):
        query = request.query
        if set(query) - {"kind", "id", "target", "job_id", "generation", "offset", "limit", "stream", "text_page"}:
            raise RemoteError("invalid_params", "Unsupported log query parameter")
        stream = query.get("stream", "stdout")
        if stream not in ("stdout", "stderr"):
            raise RemoteError("invalid_stream", "Select stdout or stderr")
        params = {"offset": _number(query, "offset", 0, 0, 2**53 - 1),
                  "limit": _number(query, "limit", 32768, 1, 262144)}
        kind = query.get("kind")
        if "text_page" in query and (kind != "job" or query["text_page"] != "1"):
            raise RemoteError("invalid_params", "Text pages are available for job logs")
        if kind == "operation":
            method = "operation.logs"
            params.update(id=_name(query.get("id")), stream=stream)
        elif kind == "session":
            if stream != "stdout":
                raise RemoteError("invalid_stream", "Interactive terminal output uses stdout")
            method = "session.read"
            params["id"] = _name(query.get("id"))
        elif kind == "job":
            if "generation" in query:
                manager.lifecycle.require(_name(query.get("target")), _name(query["generation"]))
            method = "job.logs"
            params.update(target=_name(query.get("target")), job_id=_name(query.get("job_id")), stream=stream)
        else:
            raise RemoteError("invalid_kind", "Select operation, session or job logs")
        encoding = manager.config.target(params["target"], "job").get("encoding", "utf-8") if query.get("text_page") else None
        record = await manager.dispatch(method, params)
        if encoding and not record.get("eof") and record.get("data_base64"):
            # job.logs has already masked known credentials. The UI receives text only.
            # Leave a partial multibyte character for the next cursor, as operation.logs does.
            decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
            data = base64.b64decode(record["data_base64"], validate=True)
            text = decoder.decode(data, final=False)
            tail, _ = decoder.getstate()
            if tail and len(tail) < len(data):
                record = {**record, "data": text, "next_offset": record["next_offset"] - len(tail)}
        return result(record)

    app.router.add_get("/ui/", static)
    app.router.add_get("/ui/{asset}", static)
    app.router.add_get("/ui/api/workflows/authoring", workflow_authoring)
    app.router.add_get("/ui/api/overview", overview)
    app.router.add_get("/ui/api/update", update_state)
    app.router.add_post("/ui/api/update/check", update_check)
    app.router.add_post("/ui/api/update/start", update_start)
    app.router.add_post("/ui/api/update/rollback", update_rollback)
    app.router.add_post("/ui/api/update/recover", update_recover)
    app.router.add_get("/ui/api/tasks", task_page)
    app.router.add_get("/ui/api/tasks/{id}", task)
    app.router.add_post("/ui/api/tasks/{id}/{action:refresh|cancel}", task_action)
    app.router.add_post("/ui/api/targets/{name}/check", check)
    app.router.add_get("/ui/api/targets/{name}/observations", observations)
    app.router.add_get("/ui/api/task-groups/{group:active|attention}", task_group)
    app.router.add_post("/ui/api/targets/{name}/health", health)
    app.router.add_post("/ui/api/tasks/{id}/cleanup", cleanup)
    app.router.add_get("/ui/api/logs", logs)
    from .console_api import install_console_api
    install_console_api(app, manager)
    from .testing_console import install_testing_console
    install_testing_console(app, manager)
    from .console_files import install_files_console
    install_files_console(app, manager)

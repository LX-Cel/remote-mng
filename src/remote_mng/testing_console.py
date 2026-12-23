"""Bounded developer test management routes under the existing local UI boundary."""
from __future__ import annotations

import tempfile
import time
import uuid

from aiohttp import web

from .console_http import (
    CONSOLE_HEADERS,
    console_name,
    console_number,
    public_console_result,
    read_console_object,
)
from .errors import RemoteError
from .session_identity import REQUEST_SOURCE
from .testing_export import write_evidence


_ACTIONS = {
    "config": ("test.config.put", {"config", "expected_revision", "dry_run"}),
    "preflight": ("test.preflight", {"target", "test", "parameters"}),
    "run": ("test.run", {"target", "test", "parameters", "request_id", "expected_revision"}),
    "replay": ("test.replay", {"test", "definition", "text", "run_id"}),
    "resume": ("test.resume", {"target"}),
    "pause": ("test.pause", {"target"}),
}
_RUN_ACTIONS = {
    "cancel": ("test.cancel", {"request_id", "expected_state"}),
    "reconcile": ("test.reconcile", {"expected_state"}),
    "resolve": ("test.resolve", {"note", "confirm", "expected_state"}),
    "cleanup": ("test.cleanup", {"dry_run", "expected_plan", "expected_state"}),
}


def install_testing_console(app, manager):
    """Expose explicit test actions, never a generic manager RPC endpoint."""

    async def call(method, params):
        source = REQUEST_SOURCE.set("developer_console")
        try:
            return await manager.dispatch(method, params)
        finally:
            REQUEST_SOURCE.reset(source)

    async def get_config(request):
        if request.query:
            raise RemoteError("invalid_params", "Test configuration takes no query parameters")
        return public_console_result(await call("test.config.get", {}))

    async def catalog(request):
        if set(request.query) - {"target"}:
            raise RemoteError("invalid_params", "Test catalog accepts an optional target only")
        params = {"target": console_name(request.query["target"])} if "target" in request.query else {}
        return public_console_result(await call("test.catalog", params))

    async def runs(request):
        if set(request.query) - {"target", "limit", "cursor", "query", "state"}:
            raise RemoteError("invalid_params", "Unsupported test list parameter")
        params = {"limit": console_number(request.query, "limit", 100, 1, 1000)}
        if "target" in request.query:
            params["target"] = console_name(request.query["target"])
        if "cursor" in request.query:
            params["cursor"] = console_number(request.query, "cursor", 1, 1, 2**53-1)
        for key in ("query", "state"):
            if key in request.query:
                params[key] = request.query[key]
        return public_console_result(await call("test.list", params))

    async def run_get(request):
        if request.query:
            raise RemoteError("invalid_params", "Test status takes no query parameters")
        return public_console_result(await call("test.get", {"id": console_name(request.match_info["id"], task=True)}))

    async def request_receipt(request):
        if set(request.query) != {"target", "request_id"} or len(request.query) != 2:
            raise RemoteError("invalid_params", "Provide the original target and request ID")
        return public_console_result(await call("test.request.get", {"target": console_name(request.query["target"]),
                                                     "request_id": request.query["request_id"]}))

    async def logs(request):
        if set(request.query) - {"offset", "limit"}:
            # Raw archives have a different disclosure policy. Normal UI reads
            # never silently switch to a raw/base64 stream.
            raise RemoteError("invalid_params", "The console reads normalized test logs only")
        return public_console_result(await call("test.logs", {
            "id": console_name(request.match_info["id"], task=True), "stream": "normalized",
            "offset": console_number(request.query, "offset", 0, 0, 2**53 - 1),
            "limit": console_number(request.query, "limit", 65536, 1, 262144),
        }))

    async def report(request):
        if set(request.query) - {"format"} or request.query.get("format", "json") not in {"json", "junit"}:
            raise RemoteError("invalid_params", "Choose json or junit report format")
        return public_console_result(await call("test.report", {
            "id": console_name(request.match_info["id"], task=True),
            "format": request.query.get("format", "json"),
        }))

    async def action(request):
        name = request.match_info["action"]
        mapping = _RUN_ACTIONS if "id" in request.match_info else _ACTIONS
        method, fields = mapping[name]
        params = await read_console_object(request, fields)
        if "id" in request.match_info:
            params["id"] = console_name(request.match_info["id"], task=True)
        value = await call(method, params)
        if method not in {"test.preflight", "test.replay"}:
            # Never audit commands, parameters, transcript text or manual notes:
            # they may contain device-specific confidential data.
            audit = {"id": "console-" + uuid.uuid4().hex, "kind": "console_audit",
                     "action": method, "source": "developer_console", "state": "succeeded",
                     "observed_at": time.time()}
            for key in ("id", "target", "request_id", "dry_run"):
                if key in params:
                    audit["test_id" if key == "id" else key] = params[key]
            manager.store.put(audit)
        return public_console_result(value)

    async def export(request):
        """Produce an authenticated snapshot without disclosing server paths."""
        params = await read_console_object(request, {"include_raw", "confirm_raw"}, limit=4096)
        include_raw = params.get("include_raw", False)
        if (not isinstance(include_raw, bool) or not isinstance(params.get("confirm_raw", False), bool)
                or (include_raw and params.get("confirm_raw") is not True)):
            raise RemoteError("raw_confirmation_required", "Explicitly confirm inclusion of restricted original evidence")
        id = console_name(request.match_info["id"], task=True)
        with tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b") as bundle:
            await write_evidence(call, id, bundle, include_raw=include_raw)
            manager.store.put({"id": "console-" + uuid.uuid4().hex, "kind": "console_audit",
                               "action": "test.export", "test_id": id, "source": "developer_console",
                               "includes_raw": include_raw, "state": "succeeded", "observed_at": time.time()})
            bundle.seek(0)
            response = web.StreamResponse(headers={"Content-Type": "application/zip",
                                                  "Content-Disposition": f'attachment; filename="{id}-evidence.zip"'})
            # Streaming begins here, so apply UI response headers before the
            # outer middleware returns and cannot change them any longer.
            response.headers.update(CONSOLE_HEADERS)
            await response.prepare(request)
            while chunk := bundle.read(65536):
                await response.write(chunk)
            await response.write_eof()
            return response

    app.router.add_get("/ui/api/testing/config", get_config)
    app.router.add_get("/ui/api/testing/catalog", catalog)
    app.router.add_get("/ui/api/testing/runs", runs)
    app.router.add_get("/ui/api/testing/requests", request_receipt)
    app.router.add_get("/ui/api/testing/runs/{id}", run_get)
    app.router.add_get("/ui/api/testing/runs/{id}/logs", logs)
    app.router.add_get("/ui/api/testing/runs/{id}/report", report)
    app.router.add_post("/ui/api/testing/runs/{id}/export", export)
    app.router.add_post("/ui/api/testing/{action:config|preflight|run|replay|resume|pause}", action)
    app.router.add_post("/ui/api/testing/runs/{id}/{action:cancel|reconcile|resolve|cleanup}", action)

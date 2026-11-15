"""Test UI actions cross the authenticated, same-origin HTTP boundary."""
from types import SimpleNamespace
import base64
import io
import json
import zipfile

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from remote_mng.dashboard import install_dashboard


TOKEN = "testing-console-" + "x" * 48


class Manager:
    def __init__(self):
        self.calls = []
        self.audit = []
        self.store = SimpleNamespace(put=self.audit.append)

    async def dispatch(self, method, params):
        self.calls.append((method, params))
        return {"id": "test-1", "state": "queued", "control_token": "NEVER_RETURN_CONTROL",
                "password": "NEVER_RETURN_PASSWORD", "data_base64": "NEVER_RETURN_RAW"}


@pytest.fixture
async def testing_ui():
    manager = Manager()
    app = web.Application()
    install_dashboard(app, manager, TOKEN, lambda: {})
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        yield client, manager


def headers(client):
    return {"Authorization": "Bearer " + TOKEN, "Origin": str(client.make_url("/")).rstrip("/")}


@pytest.mark.parametrize("path,method,params", [
    ("config", "test.config.get", {}),
    ("catalog?target=lab", "test.catalog", {"target": "lab"}),
    ("runs?target=lab&limit=10", "test.list", {"target": "lab", "limit": 10}),
    ("runs/test-1", "test.get", {"id": "test-1"}),
    ("requests?target=lab&request_id=lost", "test.request.get", {"target": "lab", "request_id": "lost"}),
    ("runs/test-1/logs?offset=21&limit=512", "test.logs", {"id": "test-1", "stream": "normalized", "offset": 21, "limit": 512}),
    ("runs/test-1/report?format=junit", "test.report", {"id": "test-1", "format": "junit"}),
])
async def test_read_routes_use_exact_methods_and_never_expose_control_or_raw(testing_ui, path, method, params):
    client, manager = testing_ui
    response = await client.get("/ui/api/testing/" + path, headers=headers(client))
    assert response.status == 200
    assert manager.calls == [(method, params)]
    assert "NEVER_RETURN" not in await response.text()
    assert manager.audit == []


@pytest.mark.parametrize("path,body,method,params", [
    ("config", {"config": {"devices": {}}, "expected_revision": "revision-1", "dry_run": True},
     "test.config.put", {"config": {"devices": {}}, "expected_revision": "revision-1", "dry_run": True}),
    ("preflight", {"target": "lab", "test": "safe", "parameters": {}}, "test.preflight", {"target": "lab", "test": "safe", "parameters": {}}),
    ("run", {"target": "lab", "test": "safe", "request_id": "stable-1", "parameters": {"data": "PRIVATE_PARAMETER"}},
     "test.run", {"target": "lab", "test": "safe", "request_id": "stable-1", "parameters": {"data": "PRIVATE_PARAMETER"}}),
    ("replay", {"definition": {"command": "PRIVATE_COMMAND"}, "text": "PRIVATE_TRANSCRIPT"},
     "test.replay", {"definition": {"command": "PRIVATE_COMMAND"}, "text": "PRIVATE_TRANSCRIPT"}),
    ("runs/test-1/cancel", {"request_id": "cancel-1"}, "test.cancel", {"id": "test-1", "request_id": "cancel-1"}),
    ("runs/test-1/reconcile", {}, "test.reconcile", {"id": "test-1"}),
    ("runs/test-1/resolve", {"note": "PRIVATE_NOTE", "confirm": True}, "test.resolve", {"id": "test-1", "note": "PRIVATE_NOTE", "confirm": True}),
    ("resume", {"target": "lab"}, "test.resume", {"target": "lab"}),
    ("pause", {"target": "lab"}, "test.pause", {"target": "lab"}),
    ("runs/test-1/cleanup", {"dry_run": False, "expected_plan": "plan-1"}, "test.cleanup", {"id": "test-1", "dry_run": False, "expected_plan": "plan-1"}),
    ("runs/test-1/cancel", {"request_id": "cancel-1", "expected_state": "queued"},
     "test.cancel", {"id": "test-1", "request_id": "cancel-1", "expected_state": "queued"}),
    ("runs/test-1/reconcile", {"expected_state": "running"}, "test.reconcile", {"id": "test-1", "expected_state": "running"}),
    ("runs/test-1/resolve", {"note": "PRIVATE_NOTE", "confirm": True, "expected_state": "needs_attention"},
     "test.resolve", {"id": "test-1", "note": "PRIVATE_NOTE", "confirm": True, "expected_state": "needs_attention"}),
    ("runs/test-1/cleanup", {"dry_run": True, "expected_state": "completed"},
     "test.cleanup", {"id": "test-1", "dry_run": True, "expected_state": "completed"}),
])
async def test_actions_forward_validated_intent_and_audit_identifiers_only(testing_ui, path, body, method, params):
    client, manager = testing_ui
    response = await client.post("/ui/api/testing/" + path, headers=headers(client), json=body)
    assert response.status == 200
    assert manager.calls == [(method, params)]
    assert "PRIVATE_" not in str(manager.audit)
    assert "NEVER_RETURN" not in await response.text()
    if method in {"test.preflight", "test.replay"}:
        assert manager.audit == []
    else:
        assert manager.audit[0]["action"] == method
        assert manager.audit[0]["source"] == "developer_console"


@pytest.mark.parametrize("method,path,body,status", [
    ("get", "config?method=exec.start", None, 400),
    ("get", "catalog?command=exit", None, 400),
    ("get", "runs?limit=1001", None, 400),
    ("get", "runs/test-1?target=other", None, 400),
    ("get", "requests?target=lab&request_id=one&request_id=two", None, 400),
    ("get", "runs/test-1/logs?stream=raw", None, 400),
    ("get", "runs/test-1/logs?offset=-1", None, 400),
    ("get", "runs/test-1/report?format=html", None, 400),
    ("post", "run", {"method": "exec.start", "command": "exit"}, 400),
    ("post", "runs/test-1/resolve", {"id": "other", "confirm": True}, 400),
    ("post", "exec.start", {"command": "exit"}, 404),
])
async def test_routes_are_bounded_not_generic_rpc(testing_ui, method, path, body, status):
    client, manager = testing_ui
    kwargs = {"headers": headers(client)}
    if body is not None:
        kwargs["json"] = body
    response = await getattr(client, method)("/ui/api/testing/" + path, **kwargs)
    assert response.status == status
    assert manager.calls == []


async def test_actions_require_token_and_matching_origin(testing_ui):
    client, manager = testing_ui
    path = "/ui/api/testing/run"
    assert (await client.post(path, headers={"Authorization": "Bearer " + TOKEN}, json={})).status == 403
    assert (await client.post(path, headers={"Origin": str(client.make_url("/")).rstrip("/")}, json={})).status == 401
    assert (await client.post(path, headers={**headers(client), "Origin": "https://example.test"}, json={})).status == 403
    assert manager.calls == []


@pytest.mark.parametrize("payload,status", [
    ('{"target":"first","target":"second"}', 400),
    ('{"parameters":{"x":NaN}}', 400),
    ('[]', 400),
    ('x' * 270000, 413),
], ids=["duplicate", "nonfinite", "array", "oversized"])
async def test_actions_reject_ambiguous_and_oversized_json(testing_ui, payload, status):
    client, manager = testing_ui
    response = await client.post("/ui/api/testing/run", headers=headers(client), data=payload)
    assert response.status == status
    assert manager.calls == []


async def test_test_script_is_local_with_existing_strict_csp(testing_ui):
    client, manager = testing_ui
    response = await client.get("/ui/testing.js")
    assert response.status == 200
    assert response.content_type == "application/javascript"
    assert "script-src 'self'" in response.headers["Content-Security-Policy"]
    assert "unsafe-inline" not in response.headers["Content-Security-Policy"]
    assert "innerHTML" not in await response.text()
    assert manager.calls == []


@pytest.mark.parametrize("include_raw", [False, True])
async def test_evidence_export_pages_snapshot_with_explicit_raw_confirmation(testing_ui, include_raw):
    from remote_mng.core import REQUEST_SOURCE
    client, manager = testing_ui
    source = REQUEST_SOURCE.get()
    normalized = ("evidence 中文\n" * 30000).encode()
    raw = b"\xff\xfe\x1b[32mRAW\x1b[0m" * 30000

    async def dispatch(method, params):
        assert REQUEST_SOURCE.get() == "developer_console"
        manager.calls.append((method, params))
        if method == "test.get":
            return {"id": params["id"], "state": "completed", "control_token": "NEVER_RETURN",
                    "raw_capture": {"source": "terminal_application_bytes", "lossless": True}}
        if method == "test.report":
            return {"report": {"events": [{"event": "completed", "time": 1}], "run": {"id": params["id"]}}}
        data = raw if params["stream"] == "raw" else normalized
        start, stop = params["offset"], min(len(data), params["offset"] + params["limit"])
        if params["stream"] == "normalized":
            # Match the engine's UTF-8-safe pagination rather than inventing
            # broken text pages at an arbitrary byte boundary.
            while stop < len(data) and data[stop] & 0xC0 == 0x80:
                stop += 1
        page = data[start:stop]
        return {"data": page.decode() if params["stream"] == "normalized" else "",
                "data_base64": base64.b64encode(page).decode(), "next_offset": stop, "size": len(data), "eof": stop >= len(data)}

    manager.dispatch = dispatch
    path = "/ui/api/testing/runs/test-1/export"
    if include_raw:
        denied = await client.post(path, headers=headers(client), json={"include_raw": True})
        assert denied.status == 400
        assert manager.calls == []
    response = await client.post(path, headers=headers(client), json={"include_raw": include_raw, "confirm_raw": include_raw})
    assert response.status == 200
    assert response.content_type == "application/zip"
    assert response.headers["Cache-Control"] == "no-store"
    assert "script-src 'self'" in response.headers["Content-Security-Policy"]
    with zipfile.ZipFile(io.BytesIO(await response.read())) as bundle:
        assert bundle.read("normalized.log") == normalized
        assert json.loads(bundle.read("manifest.json"))["includes_raw"] is include_raw
        assert json.loads(bundle.read("events.jsonl"))["event"] == "completed"
        assert "NEVER_RETURN" not in bundle.read("task.json").decode()
        if include_raw:
            assert bundle.read("raw.bin") == raw
        else:
            assert "raw.bin" not in bundle.namelist()
            assert not any(params.get("stream") == "raw" for _, params in manager.calls)
    assert len([1 for method, _ in manager.calls if method == "test.logs"]) >= 2
    assert manager.audit[0]["includes_raw"] is include_raw
    assert REQUEST_SOURCE.get() == source

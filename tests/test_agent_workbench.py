"""Short actions and read-only handoff from real manager records."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from remote_mng import agent_actions, cli, mcp_server, request_journal, workbench
from remote_mng.client import Client
from remote_mng.dashboard import install_dashboard
from remote_mng.errors import RemoteError
from remote_mng.session_identity import cli_source
from test_console_api import TOKEN, headers
from test_shared_terminal_cli import workbench as terminal  # noqa: F401
from test_workflow_runner import WORK, definition, manager, step, wait_run  # noqa: F401
from test_workflow_places import place
from test_testing_journeys import lab, submit as submit_test, wait_for  # noqa: F401
from test_workflow_managed_test import save, submit, workflow


@pytest.mark.parametrize("leading", [["--json"], ["--client-id", "run", "--home=/tmp/x"], []])
def test_small_parser_and_regular_entry_share_the_same_flags(leading):
    for tail in (["run", "host", "ls"], ["status", "host", "first", "--wait", "1"],
                 ["transfer", "device", "a", "/b", "--download", "--request-id", "fixed"]):
        argv = leading + tail
        assert cli._quick_invocation(argv)
        assert cli.build_parser(quick=True).parse_args(argv) == cli.build_parser().parse_args(argv)
    assert not cli._quick_invocation(["--home", "run", "workflow", "status", "id"])


async def test_cli_generated_id_is_recorded_before_any_write_and_points_to_original(terminal, tmp_path, monkeypatch):  # noqa: F811
    mgr, _, connections = terminal
    fake = cli.Client
    monkeypatch.setattr(fake, "runtime", tmp_path, raising=False)

    async def call(*args):
        return await cli.dispatch(cli.build_parser(quick=True).parse_args(args))

    result = await call("run", "board", "pwd")
    assert set(result) == {"state", "request_id", "output", "exit_code"}
    assert result["output"] == "actual echo\r\n" and result["exit_code"] == 0
    assert len(json.dumps(result)) < 180
    rid = result["request_id"]
    assert request_journal.list_requests(tmp_path, cli_source(), kind="shell")["items"][0]["request_id"] == rid
    assert await call("status", "board", rid) == result
    assert await call("run", "board", "pwd", "--request-id", rid) == result
    full = await call("status", "board", rid, "--full")
    assert full["command"] == "pwd" and full["session_id"]
    with pytest.raises(RemoteError, match="different shared command"):
        await call("run", "board", "other", "--request-id", rid)
    assert len(connections[0].writes) == 2  # probe plus one write
    proposal = await mgr.dispatch("workbench.draft", {"ids": [full["id"]]})
    assert proposal["definition"]["steps"][0]["action"] == "pwd"
    assert proposal["bindings"] == {"device1": "board"}
    assert proposal["warnings"]
    assert len(connections[0].writes) == 2


async def test_compact_receipts_keep_gaps_and_do_not_hide_wait_timeouts(tmp_path):
    fake = Client(tmp_path)
    fake.caller = cli_source("a")
    original = {"kind": "session_exec", "state": "unknown", "tracking": True, "request_id": "r", "session_id": "s",
                "observation": {"data": "do-not-show", "truncated": True, "gap": True}, "sensitive": True}
    async def observe(method, params):
        assert method == "session.shared.get"
        await asyncio.sleep(.01)
        return original
    fake.call = observe
    result = await agent_actions.status(fake, "lab", "r", wait=.005)
    assert result["wait_timed_out"] and result["gap"] and result["truncated"] and "output" not in result
    record = {"kind": "transfer", "state": "unknown", "target": "lab", "reason": "manager_receipt_not_found",
              "request_id": "lost", "created_by": fake.caller}
    fake.call = AsyncMock(return_value=record)
    response = await agent_actions.status(fake, "lab", "lost", transfer=True, wait=30)
    assert response["state"] == "unknown" and response["request_id"] == "lost" and "id" not in response
    fake.caller = cli_source("b")
    with pytest.raises(RemoteError, match="does not match"):
        await agent_actions.status(fake, "lab", "lost", transfer=True, full=True)


async def test_small_mcp_toolset_and_local_discovery(tmp_path, monkeypatch):
    async def read(self, method, params):
        assert method == "target.list"
        return [{"name": "lab", "config": {"host": "private", "protocol": "ssh"}}]
    monkeypatch.setattr(Client, "call", read)
    server = mcp_server.create_server(tmp_path, compact=True)
    names = {tool.name for tool in await server.list_tools()}
    assert names == {"run", "status", "transfer", "inspect_devices", "wait_return", "observe", "request_handoff",
                     "terminal_look", "terminal_show", "terminal_blocks", "terminal_output", "terminal_compare",
                     "terminal_context", "terminal_timeline", "terminal_mark", "terminal_guide", "session_shared",
                     "project_context", "verify_preflight", "verify_run", "verify_resume",
                     "workflow_preflight", "workflow_run", "workflow_report", "workflow_list", "workflow_status"}
    response = await server.call_tool("inspect_devices", {})
    assert "private" not in str(response) and "lab" in str(response)


@pytest.mark.parametrize("compact", [True, False])
async def test_mcp_explicit_terminal_uses_stable_intent_and_compact_hides_lease(tmp_path, monkeypatch, compact):
    calls = []

    async def call(self, method, params):
        assert method == "session.shared.ensure"
        calls.append(params)
        return {"id": "fresh", "state": "open", "target": "lab", "control_token": "fixture-private",
                "duplicate": len(calls) > 1, "request_id": params["request_id"]}

    monkeypatch.setattr(Client, "call", call)
    server = mcp_server.create_server(tmp_path, compact=compact, client_id="workbench-a")
    params = {"target": "lab", "request_id": "independent", "new": True}
    for _ in range(2):
        result = await server.call_tool("session_shared", params)
        assert not result.is_error and "fresh" in str(result) and "independent" in str(result)
        if compact:
            assert "fixture-private" not in str(result)
    assert calls == [{**params, "session_id": None}] * 2


async def test_explicit_identity_takes_priority_and_handoff_hides_token(tmp_path, monkeypatch):
    identities = []
    async def read(self, method, params):
        identities.append(self.caller["id"])
        assert method == "session.shared.ensure"
        return {"id": "shared", "target": "lab", "state": "open", "control_token": "fixture-private"}
    monkeypatch.setattr(Client, "call", read)
    monkeypatch.setenv("RMG_CLIENT_ID", "host")
    for identifier in ("conversation-a", "conversation-b", "conversation-a"):
        server = mcp_server.create_server(tmp_path, compact=True, client_id=identifier)
        response = await server.call_tool("request_handoff", {"target": "lab", "session_id": "shared"})
        assert not response.is_error and "fixture-private" not in str(response)
    assert identities == ["conversation-a", "conversation-b", "conversation-a"]


async def test_journal_only_recovers_own_missing_intent(tmp_path):
    client = Client(tmp_path)
    client.caller = cli_source("first")
    rid = request_journal.reserve(client.runtime, "session.shared.run", {"target": "lab"}, client.caller)
    client.call = AsyncMock(side_effect=RemoteError("not_found", "No receipt"))
    result = await agent_actions.status(client, "lab", rid)
    assert result["state"] == "unknown" and result["reason"] == "manager_receipt_not_found"
    client.caller = cli_source("second")
    with pytest.raises(RemoteError) as rejected:
        await agent_actions.status(client, "lab", rid)
    assert rejected.value.code == "not_found"


@pytest.mark.parametrize("short", [True, False])
async def test_rpc_does_not_follow_redirects(tmp_path, short):
    calls = []
    async def redirect(request):
        calls.append(request.path)
        raise web.HTTPTemporaryRedirect(location="/forbidden")

    app = web.Application()
    app.router.add_post("/{path}", redirect)
    client = Client(tmp_path)
    client.short_lived = short
    async with TestServer(app, host="127.0.0.1") as server:
        with pytest.raises(RemoteError) as rejected:
            await client.request({"port": server.port, "token": "loopback"}, "server.ping")
        assert rejected.value.code == "daemon_rejected"
    assert calls == ["/rpc"]


async def test_short_client_cancellation(tmp_path):
    started = asyncio.Event()
    closed = asyncio.Event()
    async def handler(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        started.set()
        await reader.read()
        writer.close()
        closed.set()

    client = Client(tmp_path)
    client.short_lived = True
    async with await asyncio.start_server(handler, "127.0.0.1", 0) as server:
        request = asyncio.create_task(client.request({"port": server.sockets[0].getsockname()[1],
                                                      "token": "loopback"}, "operation.wait"))
        await asyncio.wait_for(started.wait(), 5)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        await asyncio.wait_for(closed.wait(), 2)


async def test_draft_projects_only_chosen_verified_records_and_guards_identity(manager, tmp_path):  # noqa: F811
    async with place(manager, "lab", tmp_path / "lab", lambda cmd: 0) as commands:
        src = tmp_path / "bundle.tgz"
        src.write_bytes(b"made locally")
        upload = await manager.transfer_start("lab", str(src), "/bundle.tgz")
        receipt = await manager.operation_wait(upload["id"], 5)
        assert receipt["state"] == "succeeded"
        op = await manager.exec_start("lab", "check", cwd="/tmp")
        await manager.operation_wait(op["id"], 5)
        chosen = [op["id"], upload["id"]]
        view = workbench.draft(manager, chosen)
        a, b = view["definition"]["steps"]
        assert a["source"] == "bundle.tgz" and a["overwrite"] is False
        assert b["cwd"] == "/tmp" and b["needs"] == [a["id"]]
        assert str(tmp_path) not in json.dumps(view)
        app = web.Application()
        install_dashboard(app, manager, TOKEN, lambda: {})
        async with TestClient(TestServer(app, host="127.0.0.1")) as client:
            path = "/ui/api/workbench/draft"
            assert (await client.post(path, json={"ids": chosen})).status in (401, 403)
            response = await client.post(path, json={"ids": chosen}, headers=headers(client))
            assert (await response.json())["result"]["definition"] == view["definition"]
        assert len(commands) == 1
        for bad in ({"sensitive": True}, {"requires_environment": True}, {"state": "unknown"},
                    {"command": "mysql -p fixture"}, {"command": "curl --user user:fixture"},
                    {"command": "echo $API_TOKEN"}, {"command": "echo [REDACTED]"},
                    {"command": "echo {{steps.some.output}}"}, {"command": "x\ny"}):
            manager.store.update(op["id"], **bad)
            with pytest.raises(RemoteError):
                workbench.draft(manager, [op["id"]])
            manager.store.update(op["id"], sensitive=False, requires_environment=False, state="succeeded", command="check")
        manager.store.put({**manager.store.get(op["id"]), "id": "stale-reference", "target_generation": "wrong"})
        with pytest.raises(RemoteError, match="身份"):
            workbench.draft(manager, ["stale-reference"])


async def test_report_compares_historical_snapshots_not_current_devices(manager, tmp_path):  # noqa: F811
    root = tmp_path / "project"
    root.mkdir()
    git = root / ".git"
    git.mkdir()
    (git / "HEAD").write_text("a" * 40 + "\n")
    doc = definition(step("build", "local", "echo ok"), roles=[WORK])
    runner = manager.workflows.runner
    async def execute(request):
        run = await runner.start("project", doc, {"project": str(root)}, {}, request, 1)
        return await wait_run(runner, run["id"])
    old = await execute("first")
    (git / "HEAD").write_text("b" * 40)
    new = await execute("second")
    (git / "HEAD").write_text("c" * 40)
    report = await manager.dispatch("workbench.report", {"run_id": new["id"]})
    assert report["baseline"] == old["id"]
    assert report["test_verdict"] == "not_evaluated"
    assert report["changes"] == [{"id": "project", "field": "head", "before": "a" * 40, "after": "b" * 40}]
    assert report["timeline"][0]["state"] == "succeeded"
    assert str(root) not in json.dumps(report)
    with pytest.raises(RemoteError, match="同一个工作流"):
        workbench.report(manager, new["id"], new["id"])


async def test_original_test_evidence_reused_without_resubmitting(lab):  # noqa: F811
    mgr, simulator, _ = lab
    binding = await save(mgr, workflow())
    run_id = await submit(mgr, binding)
    run = await wait_run(mgr.workflows.runner, run_id)
    report = workbench.report(mgr, run_id)
    assert report["test_verdict"] == "pass"
    rid = run["steps"][0]["resource"]["test_run_id"]
    assert report["timeline"][0]["test_run_id"] == rid
    with pytest.raises(RemoteError, match="已有工作流"):
        workbench.draft(mgr, [rid])
    assert len(simulator.starts) == 1


async def test_standalone_test_requires_complete_receipt(lab, monkeypatch):  # noqa: F811
    mgr, simulator, _ = lab
    rid = (await submit_test(mgr, "independent"))["id"]
    receipt = await wait_for(mgr, rid)
    assert receipt["state"] == "completed" and receipt["verdict"] == "pass"
    assert workbench.complete_verdict(receipt)
    proposal = workbench.draft(mgr, [rid])
    assert proposal["definition"]["steps"][0]["test"] == "sim-prbs"
    assert proposal["definition"]["steps"][0]["parameters"] == receipt["parameters"]
    monkeypatch.setattr(mgr.testing, "get", lambda _: {**receipt, "evidence": []})
    with pytest.raises(RemoteError):
        workbench.draft(mgr, [rid])
    assert len(simulator.starts) == 1


def test_workspace_or_parameter_changes_are_detected_without_values():
    def example(secret):
        return {"workspaces": ["proj"], "bindings": {"proj": secret},
                "definition": {"steps": [{"id": "test", "parameters": {"setting": secret}, "cwd": secret}]}}
    changes = list(workbench._private_changes(example("one-private"), example("two-private")))
    assert {item["field"] for item in changes} == {"workspace", "parameters", "cwd"}
    assert "private" not in json.dumps(changes)


@pytest.mark.parametrize("mode", ["cli", "mcp", "compact"])
async def test_review_to_verdict_one_call_and_recovery(lab, monkeypatch, tmp_path, mode):  # noqa: F811
    mgr, simulator, _ = lab
    binding = await save(mgr, workflow())
    review = await mgr.dispatch("workflow.preflight", binding)
    token = review["review_token"]

    async def call(self, method, params):
        return await mgr.dispatch(method, params)
    monkeypatch.setattr(Client, "call", call)
    if mode == "cli":
        parser = cli.build_parser()
        async def invoke(*args):
            return await cli.dispatch(parser.parse_args(["--home", str(tmp_path), "workflow", *args]))
        args = ["run", binding["id"], "--request-id", "reviewed", "--revision", str(binding["revision"]),
                "--review-token", token, "--wait"]
        with pytest.raises(RemoteError):
            await invoke(*args, "--wait-timeout", "0")
        assert not simulator.starts
        first = await invoke(*args)
        original = await invoke("report", first["id"], "--wait")
    else:
        server = mcp_server.create_server(tmp_path, compact=mode == "compact")
        async def invoke(name, data):
            reply = await server.call_tool(name, data)
            assert not reply.is_error
            return json.loads(reply.content[0].text)
        first = await invoke("workflow_run", {**binding, "request_id": "reviewed", "review_token": token, "wait": 10})
        original = await invoke("workflow_report", {"run_id": first["id"], "wait": 5})
    assert original == first
    assert first["test_verdict"] == "pass" and first["request_id"] == "reviewed"
    assert len(simulator.starts) == 1


async def test_observer_timeout_or_cancellation_keeps_driver_alive(lab):  # noqa: F811
    mgr, simulator, _ = lab
    binding = await save(mgr, workflow(parameters={"duration": .3, "outcome": "pass"}))
    run_id = await submit(mgr, binding)
    params = {"run_id": run_id}
    pending = await mgr.dispatch("workbench.report", {**params, "wait": .001})
    assert pending["wait_timed_out"] and pending["test_verdict"] == "unknown"
    observer = asyncio.create_task(mgr.dispatch("workbench.report", {**params, "wait": 15}))
    await asyncio.sleep(.005)
    observer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await observer
    outcome = await mgr.dispatch("workbench.report", {**params, "wait": 10})
    assert outcome["test_verdict"] == "pass" and len(simulator.starts) == 1

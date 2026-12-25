"""Independent callers can recover a lost first reply without guessing or resending."""
import asyncio
import json

import aiohttp
import asyncssh
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer as LoopbackServer

from remote_mng.client import Client
from remote_mng.config import Config, atomic_json
from remote_mng.errors import RemoteError
from remote_mng.request_journal import reserve
from remote_mng.session_identity import caller_scope, cli_source
from test_cli_mcp import _run_cli, _wait_stopped
from test_transports import TestSSHServer


async def test_cli_processes_recover_lost_replies_on_same_device(tmp_path):
    executions = []
    command = "check-independent-intent"

    async def observe(process):
        executions.append(process.command)
        process.exit(0)

    key = asyncssh.generate_private_key("ssh-ed25519")
    async with await asyncssh.create_server(TestSSHServer, "127.0.0.1", 0, server_host_keys=[key],
                                            process_factory=observe) as device:
        device_port = device.get_port()
        known_hosts = tmp_path / "known_hosts"
        known_hosts.write_text(f"[127.0.0.1]:{device_port} {key.export_public_key().decode()}", encoding="utf-8")
        manager = Client(tmp_path / "manager")
        Config(manager.home).put("lab", {"host": "127.0.0.1", "port": device_port, "username": "test",
                                         "known_hosts": str(known_hosts), "client_keys": [], "ssh_config": []})
        info = await manager.ensure()
        try:
            shared = Client(tmp_path / "shared-callers", autostart=False)
            async with aiohttp.ClientSession() as http:
                async def proxy(request):
                    payload = await request.json()
                    async with http.post(f"http://127.0.0.1:{info['port']}/rpc", json=payload,
                                         headers={"Authorization": "Bearer " + info["token"]}) as upstream:
                        result = await upstream.json()
                    if payload["method"] == "exec.start":
                        assert result["ok"]
                        # The manager accepted the start. Both CLI processes lose the reply.
                        request.transport.abort()
                    return web.json_response(result)

                app = web.Application()
                app.router.add_post("/rpc", proxy)
                async with LoopbackServer(app) as gateway:
                    atomic_json(shared.info_path, {**info, "port": gateway.port})
                    callers = ("agent-one", "agent-two")
                    failures = await asyncio.gather(*(_run_cli(shared.home, "--client-id", who, "exec", "lab", command)
                                                     for who in callers))
                    assert all(code != 0 and data["error"]["code"] == "daemon_unreachable" for code, data in failures)
                    # A subsequent, independent process has only its caller ID and target.
                    requests = await asyncio.gather(*(_run_cli(shared.home, "operation", "requests", "--client-id", who,
                                                              "--target", "lab", "--kind", "exec") for who in callers))
                    ids = []
                    for who, (code, page), (_, failure) in zip(callers, requests, failures):
                        assert code == 0 and len(page["items"]) == 1
                        item, = page["items"]
                        assert item["created_by"]["id"] == who and item["kind"] == "exec"
                        assert item["request_id"] == failure["error"]["details"]["request_id"]
                        ids.append(item["request_id"])
                    assert ids[0] != ids[1]
                    receipts = await asyncio.gather(*(_run_cli(shared.home, "operation", "request-get", rid) for rid in ids))
                    for who, rid, (code, receipt) in zip(callers, ids, receipts):
                        assert code == 0 and receipt["created_by"]["id"] == who and receipt["request_id"] == rid
                        assert receipt["target"] == "lab" and receipt["state"] == "succeeded"
                    assert receipts[0][1]["id"] != receipts[1][1]["id"]
                    code, conflict = await _run_cli(shared.home, "--client-id", callers[1], "exec", "lab", command,
                                                    "--request-id", ids[0])
                    assert code != 0 and conflict["error"]["code"] == "request_conflict"
                    assert executions.count(command) == 2
                    assert command.encode() not in (shared.runtime / "start-requests.sqlite3").read_bytes()
        finally:
            await manager.call("server.stop", {})
            await _wait_stopped(manager)


async def test_missing_daemon_record_is_unknown_and_journal_never_retains_inputs(tmp_path, monkeypatch):
    client = Client(tmp_path)
    owner = client.caller = cli_source("worker-a")
    secret = "must-never-appear-in-lookup-" + "42" * 9
    params = {"request_id": "my-request", "target": "lab", "command": secret, "env": {"KEY": secret}}
    reserve(client.runtime, "exec.start", params, owner)

    async def missing(method, arguments):
        assert method == "operation.request.get" and arguments["request_id"] == params["request_id"]
        raise RemoteError("not_found", "No record")

    monkeypatch.setattr(client, "_call", missing)
    record = await client.call("operation.request.get", {"request_id": params["request_id"]})
    assert record["state"] == "unknown" and record["reason"] == "manager_receipt_not_found"
    assert record["created_by"] == owner and secret not in json.dumps(record)
    assert secret.encode() not in (client.runtime / "start-requests.sqlite3").read_bytes()
    with pytest.raises(RemoteError, match="another caller or intent"):
        reserve(client.runtime, "exec.start", {**params, "command": "changed"}, owner)


async def test_lost_shared_open_is_recoverable_without_reopening(tmp_path, monkeypatch):
    from remote_mng.agent_actions import status

    client = Client(tmp_path)
    owner = client.caller = cli_source("terminal-a")
    params = {"target": "lab", "new": True, "request_id": "open-lab"}
    calls = []
    receipt = {}

    async def send(method, arguments):
        calls.append(method)
        if method == "session.shared.ensure":
            if not arguments.get("new"):
                return {"id": "old"}
            raise RemoteError("connection_lost", "The reply was lost")
        if method == "operation.request.get" and receipt:
            return receipt
        raise RemoteError("not_found", "No matching receipt")

    monkeypatch.setattr(client, "_call", send)
    await client.call("session.shared.ensure", {"target": "lab"})
    assert not (await client.call("operation.requests"))["items"]
    with pytest.raises(RemoteError, match="reply was lost"):
        await client.call("session.shared.ensure", params)
    item, = (await client.call("operation.requests", {"kind": "session"}))["items"]
    assert item["request_id"] == "open-lab"
    calls.clear()
    assert (await status(client, "lab", "open-lab"))["state"] == "unknown"
    receipt.update(item, state="open", id="new-terminal", shared=True, control_token="fixture-private")
    found = await status(client, "lab", "open-lab")
    assert found["id"] == "new-terminal" and "control_token" not in found
    with pytest.raises(RemoteError, match="No matching receipt"):
        await status(client, "another", "open-lab")
    client.caller = cli_source("terminal-b")
    with pytest.raises(RemoteError, match="No matching receipt"):
        await status(client, "lab", "open-lab")
    assert set(calls) == {"session.shared.get", "operation.request.get"}
    assert item["created_by"] == owner


async def test_job_start_duplicate_only_reads_original_submission(tmp_path, monkeypatch):
    from remote_mng.core import Manager

    manager = Manager(tmp_path)
    manager.config.put("lab", {"host": "127.0.0.1"})
    ids = []

    class Helper:
        async def start(self, command, cwd, env, job_id):
            ids.append(job_id)
            return {"job_id": job_id, "state": "running"}

    monkeypatch.setattr(manager, "jobs", lambda target: Helper())
    try:
        with caller_scope(cli_source("agent-one")):
            start = await manager.job_start("lab", "original", request_id="stable-job")
            repeated = await manager.job_start("lab", "original", request_id="stable-job")
            assert repeated["duplicate"] and repeated["operation_id"] == start["operation_id"]
            assert ids == [start["job_id"]]
            record = manager.operation_request_get("stable-job")
            assert record["job_id"] == start["job_id"] and record["created_by"]["id"] == "agent-one"
        with caller_scope(cli_source("agent-two")), pytest.raises(RemoteError, match="another start"):
            await manager.job_start("lab", "original", request_id="stable-job")
        assert len(ids) == 1
    finally:
        await manager.close()


async def test_mcp_and_disconnected_cli_read_same_caller_journal(tmp_path, monkeypatch):
    from mcp.server.mcpserver.exceptions import ToolError
    from remote_mng.mcp_server import create_server

    async def dropped(self, method, params):
        assert method == "exec.start"
        raise RemoteError("daemon_unreachable", "Lost first reply", {"outcome": "unknown"})

    monkeypatch.setattr(Client, "_call", dropped)
    monkeypatch.setenv("RMG_CLIENT_ID", "mcp-recover")
    server = create_server(home=tmp_path)
    with pytest.raises(ToolError, match="request_id"):
        await server.call_tool("exec_start", {"target": "lab", "command": "private-input"})
    response = await server.call_tool("operation_requests", {"target": "lab"})
    record, = response.structured_content["items"]
    code, page = await _run_cli(tmp_path, "--client-id", "mcp-recover", "operation", "requests", "--target", "lab")
    assert code == 0 and page["items"] == [record] and record["created_by"]["id"] == "mcp-recover"
    assert not (tmp_path / "runtime/server.json").exists()


async def test_task_step_records_actual_caller_and_nested_resource(tmp_path, monkeypatch):
    from remote_mng.core import Manager
    from remote_mng import transports

    async def run(*args, **kwargs):
        return {"stdout": "", "stderr": "", "exit_code": 0}

    monkeypatch.setattr(transports, "run_command", run)
    manager = Manager(tmp_path)
    try:
        manager.config.put("lab", {"host": "127.0.0.1"})
        with caller_scope(cli_source("planner")):
            manager.taskbook.create("shared-task", "Check", "lab")
        with caller_scope(cli_source("executor")):
            step = await manager.taskbook.invoke("shared-task", "exec.start", {"target": "lab", "command": "check"}, "s1")
        task = await manager.taskbook.get("shared-task")
        assert task["created_by"]["id"] == "planner"
        assert task["steps"][0]["created_by"]["id"] == step["result"]["created_by"]["id"] == "executor"
    finally:
        await manager.close()

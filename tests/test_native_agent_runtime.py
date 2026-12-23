"""Local Agent CLI parity without a browser, trusted account changes or network model calls."""
import asyncio
import json
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from remote_mng import cli, mcp_server
from remote_mng.agent_runs import Run
from remote_mng.agent_runtime import agent_runtime
from remote_mng.client import Client
from remote_mng.core import Manager
from remote_mng.errors import RemoteError
from remote_mng.session_identity import caller_scope
from test_agent_cli_roundtrip import command, dashboard  # noqa: F401
from test_cli_mcp import _run_cli, _wait_stopped  # noqa: F401


async def _observe(client, run_id, ticket, marker=None):
    async with asyncio.timeout(20):
        while True:
            receipt = await client.call("agent.run.get", {"id": run_id, "owner": ticket})
            if receipt["state"] not in ("starting", "running"):
                assert not marker, receipt
                return receipt
            if marker and marker in receipt["output"]:
                return receipt
            await asyncio.sleep(0.04)


async def test_local_agent_cli_profile_batch_and_interactive_from_mcp(tmp_path, command):  # noqa: F811
    home = tmp_path / "runtime"
    client = Client(home=home, autostart=False)
    client.caller = {"kind": "agent", "id": "reviewer"}

    async def call(*args):
        code, result = await _run_cli(home, "--client-id", "reviewer", "agent", *args)
        assert code == 0, result
        return result

    try:
        assert (await _run_cli(home, "server", "start"))[0] == 0
        inspected = await call("profile", "inspect", command)
        options = (command, "--fingerprint", inspected["fingerprint"], "--confirm")
        assert (await call("profile", "probe", *options))["mode"] == "batch"
        profile = (await call("profile", "save", *options, "--name", "本地助手", "--set-default"))["profile"]
        assert (await call("profile", "list"))["default_id"] == profile["id"]
        mcp = mcp_server.create_server(home=home, client_id="reviewer")
        tools = {tool.name: tool for tool in await mcp.list_tools()}
        assert tools["agent_run_preview"].annotations.read_only_hint
        assert tools["agent_run_start"].annotations.destructive_hint
        assert tools["agent_profile_save"].input_schema["properties"]["confirmed"]["default"] is False
        for mode in ("batch", "interactive"):
            preview = await call("run", "preview", "test", "--mode", mode)
            ticket = preview["request_id"]
            start = {"preview_id": preview["preview_id"], "request_id": ticket}
            with pytest.raises(ToolError, match="invalid_params"):
                await mcp.call_tool("agent_run_start", start)
            result = await mcp.call_tool("agent_run_start", {**start, "confirmed": True})
            assert not result.is_error
            run_id = result.structured_content["id"]
            assert (await call("run", "lookup", ticket))["id"] == run_id
            assert (await call("run", "start", preview["preview_id"], "--request-id", ticket, "--confirm"))["id"] == run_id
            assert ticket not in json.dumps(await call("run", "list"))
            assert (await call("run", "get", run_id))["status_only"]
            if mode == "interactive":
                assert not (await _observe(client, run_id, ticket, "CODEAGENT_READY"))["sent"]
                assert (await call("run", "resize", run_id, "100", "28", "--owner", ticket))["accepted"]
                assert (await call("run", "send", run_id, "--owner", ticket))["accepted"]
            final = await _observe(client, run_id, ticket)
            assert final["state"] == "succeeded" and final["manual"] is False, final
            assert final["result"]["kind"] == "analysis"
            assert (await call("run", "get", run_id, "--owner", ticket))["result"] == final["result"]
            assert (await mcp.call_tool("agent_run_get", {"id": run_id})).structured_content["status_only"]
            owned = await mcp.call_tool("agent_run_get", {"id": run_id, "owner": ticket})
            assert owned.structured_content["result"] == final["result"]
        current = (await call("profile", "default", profile["id"], "--confirm"))["profiles"][-1]
        assert set(current["verified_modes"]) == {"interactive", "batch"}
        assert not (await call("profile", "remove", profile["id"], "--confirm"))["default_id"]
    finally:
        if await client.healthy(client.info()):
            await client.call("server.stop", {})
            await _wait_stopped(client)


async def test_native_readers_only_get_status_without_origin_and_private_ticket(tmp_path):
    manager = Manager(tmp_path / "manager")
    runtime = agent_runtime(manager)
    author = {"kind": "agent", "id": "reviewer"}
    ticket = "private-test-ticket"
    try:
        with caller_scope(author):
            for native in (False, True):
                plan = dict(origin=runtime.origin(native), goal="private-goal", refs={"key": "private-ref"},
                            prepared={"intent": "launch"}, public={"mode": "interactive"},
                            profile={"id": "local", "name": "private-name", "builtin": False})
                run = Run(plan, runtime.ticket(ticket, native), None)
                run.state = "failed"
                run.output, run.error = "private-output", "private-error"
                run.result, run.diagnosis = {"text": "private-result"}, {"evidence": "private-diagnosis"}
                runtime.runs[run.id] = run
        console_id, native_id = runtime.runs
        for actor in (author, {"kind": "agent", "id": "other"}, {"kind": "console"}):
            with caller_scope(actor):
                listed = (await manager.dispatch("agent.run.list", {}))["runs"]
                assert {row["id"] for row in listed} == {console_id, native_id}
                for row in listed:
                    assert row["state"] == "failed" and row["status_only"]
                    assert "private-" not in json.dumps(row)
                    assert (await manager.dispatch("agent.run.get", {"id": row["id"]})) == row
                with pytest.raises(RemoteError):
                    await manager.dispatch("agent.run.get", {"id": native_id, "owner": "wrong-test-ticket"})
                with pytest.raises(RemoteError):
                    await manager.dispatch("agent.run.get", {"id": console_id, "owner": ticket})
                with pytest.raises(RemoteError):
                    await manager.dispatch("agent.run.get", {"id": native_id, "after": 1})
                if actor != author:
                    with pytest.raises(RemoteError):
                        await manager.dispatch("agent.run.get", {"id": native_id, "owner": ticket})
                    with pytest.raises(RemoteError):
                        await manager.dispatch("agent.run.lookup", {"request_id": ticket})
        with caller_scope(author):
            detail = await manager.dispatch("agent.run.get", {"id": native_id, "owner": ticket, "after": 8})
            assert detail["output"] == "output" and detail["diagnosis"]["evidence"] == "private-diagnosis"
            assert (await manager.dispatch("agent.run.lookup", {"request_id": ticket}))["id"] == native_id
        # The authenticated local console can still observe all work.
        async with dashboard(manager) as api:
            rows = (await api("agent-runs"))["runs"]
            assert len(rows) == 2 and all(row["goal"] == "private-goal" for row in rows)
            assert (await api("agent-runs/" + native_id))["result"]["text"] == "private-result"
            await api("agent-runs/" + native_id, denied=True, authorized=False)
    finally:
        await manager.close()


async def test_local_agent_owner_and_approval_boundaries(tmp_path, command, monkeypatch):  # noqa: F811
    manager = Manager(tmp_path / "manager")
    runtime = agent_runtime(manager)
    try:
        info = await manager.dispatch("agent.profile.inspect", {"command": command})
        setup = {"command": command, "fingerprint": info["fingerprint"], "set_default": True}
        with pytest.raises(RemoteError):
            await manager.dispatch("agent.profile.save", setup)
        profile = (await manager.dispatch("agent.profile.save", {**setup, "confirmed": True}))["profile"]
        with caller_scope({"kind": "agent", "id": "agent-a"}):
            plan = await manager.dispatch("agent.run.preview", {"intent": "launch"})
        start = {key: plan[key] for key in ("preview_id", "request_id")}
        start["confirmed"] = True
        with pytest.raises(RemoteError):
            runtime.start(start)
        with caller_scope({"kind": "agent", "id": "agent-b"}), pytest.raises(RemoteError):
            await manager.dispatch("agent.run.start", start)
        with caller_scope({"kind": "agent", "id": "agent-a"}):
            run = await manager.dispatch("agent.run.start", start)
        params = {"id": run["id"], "owner": start["request_id"]}
        async with asyncio.timeout(15):
            while "CODEAGENT_READY" not in runtime.get(run["id"]).output:
                await asyncio.sleep(.05)
        with caller_scope({"kind": "agent", "id": "agent-b"}), pytest.raises(RemoteError):
            await manager.dispatch("agent.run.cancel", params)
        with pytest.raises(RemoteError):
            await runtime.act(run["id"], "cancel", {"owner": start["request_id"]})
        with caller_scope({"kind": "agent", "id": "agent-a"}):
            with pytest.raises(RemoteError):
                await manager.dispatch("agent.run.finish", params)
            with pytest.raises(RemoteError):
                await manager.dispatch("agent.run.input", {**params, "request_id": "a" * 16, "data": "size\r"})
            attempts = []

            async def interrupted(text):
                attempts.append(text)
                raise OSError("observation lost")

            monkeypatch.setattr(runtime.get(run["id"]).proc, "write", interrupted)
            for _ in range(2):
                with pytest.raises(RemoteError) as error:
                    await manager.dispatch("agent.run.input", {**params, "request_id": "a" * 16,
                                                               "data": "size\r", "confirmed": True})
                assert error.value.code == "agent_input_unknown"
            assert attempts == ["size\r"]
            assert (await manager.dispatch("agent.run.cancel", params))["accepted"]
            assert runtime.get(run["id"]).state == "cancelled"
        with pytest.raises(RemoteError):
            await manager.dispatch("agent.profile.remove", {"id": profile["id"]})
        with pytest.raises(RemoteError):
            await manager.dispatch("agent.run.preview", {"intent": "test", "command": command})
    finally:
        await manager.close()


async def test_custom_skill_preview_and_explicit_managed_connection(tmp_path, monkeypatch):
    home = tmp_path / "local"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    parent = tmp_path / "local-skills"
    params = {"skill_dir": str(parent)}
    server = mcp_server.create_server(home=home)
    preview = await server.call_tool("agent_preview", params)
    file = parent / "remote-mng" / "SKILL.md"
    assert Path(preview.structured_content["skill_file"]) == file and not file.exists()
    args = {"host": "custom", **params}
    with pytest.raises(ToolError, match="confirmation_required"):
        await server.call_tool("agent_connect", args)
    assert not file.exists()
    connected = await server.call_tool("agent_connect", {**args, "confirmed": True})
    assert not connected.is_error and file.is_file()
    host = connected.structured_content["id"]
    with pytest.raises(ToolError, match="confirmation_required"):
        await server.call_tool("agent_disconnect", {"host": host})
    assert file.is_file()
    disconnected = await server.call_tool("agent_disconnect", {"host": host, "confirmed": True})
    assert not disconnected.is_error and not file.exists()


@pytest.mark.parametrize("args", [["agent", "run", "list"], ["mcp"], ["target", "list"]])
def test_child_only_has_one_use_reply_route(monkeypatch, args, capsys):
    monkeypatch.setenv("RMG_AGENT_CHILD", "1")
    assert cli.main(["--json", *args]) != 0
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "agent_child_restricted"

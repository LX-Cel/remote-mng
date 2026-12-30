"""MCP remains a typed pass-through to the same Agent CLI domain methods."""
import pytest

from remote_mng import __version__, mcp_server
from remote_mng.errors import RemoteError
from test_cli_mcp import fake_client  # noqa: F401


@pytest.mark.parametrize("tool,arguments,method,expected", [
    ("activity_list", {"target": "lab", "source": "qa", "state": "active", "since": 10, "until": 20}, "activity.page",
     {"target": "lab", "target_generation": "", "source": "qa", "kind": "", "state": "active",
      "query": "", "offset": 0, "limit": 25, "since": 10, "until": 20}),
    ("target_environment", {"target": "board"}, "target.environment", {"target": "board"}),
    ("target_inspect", {"target": "board"}, "target.inspect", {"target": "board", "directory": None}),
    ("target_check", {"target": "board"}, "target.check", {"target": "board"}),
    ("target_inspect_start", {"target": "board", "request_id": "d1"}, "target.inspect.start",
     {"target": "board", "directory": None, "request_id": "d1"}),
    ("target_inspect_get", {"id": "run1"}, "target.inspect.get", {"id": "run1"}),
    ("target_environment_set", {"target": "b", "profile": "auto", "expected_target_generation": "g",
                                "expected_target_config_fingerprint": "f"}, "target.environment.set",
     {"target": "b", "profile": "auto", "expected_target_generation": "g", "expected_target_config_fingerprint": "f"}),
    ("session_prepare", {"id": "s", "tools": ["mdbctl"], "control_token": "t", "request_id": "p"},
     "session.prepare", {"id": "s", "tools": ["mdbctl"], "control_token": "t", "request_id": "p", "timeout": 10}),
    ("session_prepare_get", {"id": "s", "request_id": "p"}, "session.prepare.get", {"id": "s", "request_id": "p"}),
    ("session_exec", {"id": "s", "command": "mdbctl help", "control_token": "t", "request_id": "b",
                      "prepared_request_id": "p", "prepared_tool": "mdbctl"}, "session.exec",
     {"id": "s", "command": "mdbctl help", "control_token": "t", "request_id": "b", "timeout": 30,
      "sensitive": False, "prepared_request_id": "p", "prepared_tool": "mdbctl"}),
    ("file_browse", {"target": "board"}, "file.list", {"target": "board", "remember": True}),
    ("file_list", {"target": "board", "path": "/tmp/build files"},
     "file.list", {"target": "board", "path": "/tmp/build files"}),
    ("session_shell_enable", {"id": "s", "control_token": "token", "confirm_posix": True},
     "session.shell.enable", {"id": "s", "control_token": "token", "confirm_posix": True, "timeout": 10}),
    ("session_exec", {"id": "s", "control_token": "token", "command": "cd /tmp", "request_id": "r"},
     "session.exec", {"id": "s", "control_token": "token", "command": "cd /tmp", "request_id": "r", "timeout": 30, "sensitive": False}),
    ("session_exec_get", {"id": "s", "request_id": "r"}, "session.exec.get", {"id": "s", "request_id": "r"}),
    ("session_shared", {"target": "board", "session_id": "s"}, "session.shared.ensure",
     {"target": "board", "session_id": "s"}),
    ("session_shared_run", {"target": "board", "command": "pwd", "request_id": "r"}, "session.shared.run",
     {"target": "board", "command": "pwd", "request_id": "r", "session_id": None,
      "confirm_posix": False, "timeout": 30, "sensitive": False}),
    ("session_shared_get", {"target": "board", "request_id": "r"}, "session.shared.get",
     {"target": "board", "request_id": "r"}),
    ("session_wait_return", {"session_id": "s", "wait": 10}, "session.shared.wait-return",
     {"id": "s", "wait": 10}),
    ("session_interrupt", {"id": "s", "control_token": "token"}, "session.interrupt", {"id": "s", "control_token": "token"}),
    ("session_interrupt", {"id": "s", "control_token": "t", "request_id": "stop"}, "session.interrupt",
     {"id": "s", "control_token": "t", "request_id": "stop"}),
    ("session_interrupt_get", {"id": "s", "request_id": "stop"}, "session.interrupt.get", {"id": "s", "request_id": "stop"}),
    ("session_step", {"id": "s", "data": "show", "control_token": "t", "request_id": "r", "pattern": "OK", "normalize": True},
     "session.step", {"id": "s", "control_token": "t", "data": "show", "request_id": "r", "pattern": "OK",
                      "normalize": True, "regex": False, "sensitive": False, "newline": True, "timeout": 30}),
    ("session_step_get", {"id": "s", "request_id": "r"}, "session.step.get", {"id": "s", "request_id": "r"}),
    ("session_input_get", {"id": "s", "request_id": "r"}, "session.input.get", {"id": "s", "request_id": "r"}),
    ("session_write", {"id": "s", "data": "q", "control_token": "t", "request_id": "once"},
     "session.write", {"id": "s", "data": "q", "control_token": "t", "request_id": "once", "newline": False, "sensitive": False}),
    ("task_refresh", {"id": "t"}, "task.get", {"id": "t", "refresh": True}),
    ("task_cancel", {"id": "t"}, "task.cancel", {"id": "t"}),
    ("task_cleanup", {"id": "t"}, "task.cleanup", {"id": "t", "apply": False, "expected_plan": None}),
    ("helper_health", {"target": "board"}, "job.health", {"target": "board"}),
    ("helper_install", {"target": "board"}, "job.install", {"target": "board"}),
    ("helper_cleanup", {"target": "board", "job_ids": ["j"]}, "job.cleanup",
     {"target": "board", "job_ids": ["j"], "apply": False, "expected_plan": None}),
    ("target_snapshot", {"name": "board"}, "target.snapshot", {"name": "board"}),
    ("target_patch", {"name": "board", "patch": {"port": 22}, "expected_revision": "revision"},
     "target.patch", {"name": "board", "patch": {"port": 22}, "expected_revision": "revision", "dry_run": True}),
])
async def test_new_tools_preserve_rpc_contract(fake_client, tool, arguments, method, expected):  # noqa: F811
    fake_client.responses = [{"sentinel": "domain-result", "outcome": "unknown"}]
    result = await mcp_server.create_server().call_tool(tool, arguments)
    assert fake_client.calls == [(method, expected)]
    assert result.structured_content == {"sentinel": "domain-result", "outcome": "unknown"}
    assert not result.is_error


@pytest.mark.parametrize("tool,direction", [("file_upload", "upload"), ("file_download", "download")])
async def test_transfer_controls_pass_through(fake_client, tool, direction):  # noqa: F811
    arguments = {"target": "board", "local_path": "/local", "remote_path": "/remote",
                 "concurrency": 4, "conflict": "skip-identical", "resume": True, "recursive": True}
    await mcp_server.create_server().call_tool(tool, arguments)
    assert fake_client.calls == [("transfer.start", {**arguments, "direction": direction,
                                                    "protocol": "sftp", "overwrite": False})]


async def test_mcp_publishes_running_version_and_safe_annotations(fake_client):  # noqa: F811
    server = mcp_server.create_server()
    assert server.version == __version__
    tools = {tool.name: tool for tool in await server.list_tools()}
    for name in ("session_exec_get", "session_shared_get", "session_wait_return", "session_prepare_get", "target_environment", "target_inspect",
                 "target_check", "target_inspect_start", "target_inspect_get", "helper_health", "target_snapshot", "file_list"):
        assert tools[name].annotations.read_only_hint
    for name in ("session_shell_enable", "session_exec", "session_shared", "session_shared_run", "session_interrupt",
                 "session_prepare", "target_environment_set", "helper_cleanup", "target_patch"):
        assert tools[name].annotations.destructive_hint
    assert not tools["file_browse"].annotations.read_only_hint
    assert "remember" not in tools["file_list"].input_schema["properties"]
    assert "request_id" in tools["session_exec"].input_schema["required"]
    assert tools["session_shell_enable"].input_schema["properties"]["confirm_posix"]["default"] is False
    assert tools["helper_cleanup"].input_schema["properties"]["apply"]["default"] is False
    assert fake_client.calls == []


@pytest.mark.parametrize("tool,method", [("helper_install", "job.install"), ("helper_health", "job.health")])
@pytest.mark.parametrize("code", ["shell_not_confirmed", "login_required"])
async def test_mcp_helper_preserves_telnet_detection_failure_without_retry(fake_client, tool, method, code):  # noqa: F811
    from mcp.server.mcpserver.exceptions import ToolError

    fake_client.responses = [RemoteError(code, "No business input was sent", {"business_input": "not_sent"})]
    with pytest.raises(ToolError, match=code) as error:
        await mcp_server.create_server().call_tool(tool, {"target": "telnet-board"})
    assert "not_sent" in str(error.value)
    assert fake_client.calls == [(method, {"target": "telnet-board"})]

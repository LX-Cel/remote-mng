"""Entry-point contracts: exact commands, leases, recovery evidence and real MCP."""

from __future__ import annotations

import asyncio
import io
import json
import os
from pathlib import Path
import sys
import subprocess
from types import SimpleNamespace

import pytest

from remote_mng import cli, mcp_server
from remote_mng.errors import RemoteError
from test_transports import ssh_target  # noqa: F401


class FakeClient:
    calls: list[tuple[str, dict]] = []
    instances: list[dict] = []
    responses: list = []

    def __init__(self, home=None, autostart=True):
        type(self).instances.append({"home": home, "autostart": autostart})

    async def call(self, method, params=None):
        type(self).calls.append((method, params or {}))
        result = type(self).responses.pop(0) if type(self).responses else {"ok": True}
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def fake_client(monkeypatch):
    FakeClient.calls = []
    FakeClient.instances = []
    FakeClient.responses = []
    monkeypatch.setattr(cli, "Client", FakeClient)
    monkeypatch.setattr(mcp_server, "Client", FakeClient)
    return FakeClient


def test_help_offers_a_starting_point_without_repeating_the_command_list(monkeypatch, capsys):
    monkeypatch.setenv("COLUMNS", "54")
    parser = cli.build_parser()
    help_text = " ".join(parser.format_help().split())
    assert "rmg ui" in help_text and "rmg demo" in help_text and "rmg COMMAND --help" in help_text
    assert "{look,run,status," not in help_text
    with pytest.raises(SystemExit) as result:
        parser.parse_args(["run", "--help"])
    assert result.value.code == 0
    assert "usage: rmg run " in capsys.readouterr().out


@pytest.mark.parametrize("argv", [
    ["--home", "custom home", "--json", "target", "list"],
    ["target", "--home", "custom home", "list", "--json"],
    ["target", "list", "--home", "custom home", "--json"],
    ["target", "group", "list", "--home", "custom home", "--json"],
])
def test_global_options_work_at_each_command_level(argv):
    args = cli.build_parser().parse_args(argv)
    assert args.home == "custom home"
    assert args.json is True


async def test_cli_device_packages_share_the_reviewed_local_actions(fake_client, tmp_path):
    package = {"format": "remote-mng.devices", "version": 1, "devices": []}
    output = tmp_path / "devices.json"
    fake_client.responses = [{"package": package, "count": 0}]
    args = cli.build_parser().parse_args(["target", "export", "build", "--output", str(output)])
    assert await cli.dispatch(args) == {"count": 0, "path": str(output)}
    assert json.loads(output.read_text(encoding="utf-8")) == package

    args = cli.build_parser().parse_args(["target", "import", str(output), "--rename", "build=build-copy"])
    await cli.dispatch(args)
    preview = {"package": package, "renames": {"build": "build-copy"}, "skip": []}
    assert fake_client.calls[-1] == ("console.call", {"action": "device_package.preview", "params": preview})
    args = cli.build_parser().parse_args(["target", "import", str(output), "--rename", "build=build-copy",
                                         "--apply", "--plan-id", "reviewed", "--request-id", "import-once"])
    await cli.dispatch(args)
    assert fake_client.calls[-1] == ("console.call", {"action": "device_package.import",
        "params": {**preview, "plan_id": "reviewed", "request_id": "import-once"}})


@pytest.mark.parametrize("argv,action,params", [
    (["list"], "list", {}),
    (["create", "研发板", "--revision", "0"], "create",
     {"name": "研发板", "targets": [], "expected_revision": 0}),
    (["create", "研发板", "--target", "board", "gen-1", "--revision", "0"], "create",
     {"name": "研发板", "targets": [{"name": "board", "generation": "gen-1"}], "expected_revision": 0}),
    (["rename", "group-1", "测试板", "--revision", "1"], "rename",
     {"group_id": "group-1", "name": "测试板", "expected_revision": 1}),
    (["move", "--to", "group-1", "--target", "board", "gen-1", "--target", "bmc", "gen-2", "--revision", "2"],
     "move", {"group_id": "group-1", "targets": [{"name": "board", "generation": "gen-1"},
                                                 {"name": "bmc", "generation": "gen-2"}], "expected_revision": 2}),
    (["move", "--ungrouped", "--target", "bmc", "gen-2", "--revision", "3"], "move",
     {"group_id": None, "targets": [{"name": "bmc", "generation": "gen-2"}], "expected_revision": 3}),
    (["dissolve", "group-1", "--revision", "4"], "dissolve", {"group_id": "group-1", "expected_revision": 4}),
])
def test_target_group_cli_forwards_reviewed_parameters(argv, action, params, fake_client, capsys):
    assert cli.main(["--json", "target", "group", *argv]) == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True}
    assert fake_client.calls == [("console.call", {"action": "device_group." + action, "params": params})]


@pytest.mark.parametrize("argv", [
    ["create", "lab"],
    ["dissolve", "group-1", "--revision", "latest"],
    ["move", "--to", "group-1", "--revision", "1"],
    ["move", "--to", "group-1", "--target", "board", "--revision", "1"],
    ["move", "--target", "board", "gen-1", "--revision", "1"],
    ["move", "--to", "group-1", "--ungrouped", "--target", "board", "gen-1", "--revision", "1"],
    ["list", "--task", "remote-task"],
])
def test_target_group_incomplete_or_incompatible_arguments_never_call_manager(argv, fake_client, capsys):
    assert cli.main(["--json", "target", "group", *argv]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_arguments"
    assert fake_client.calls == []


@pytest.mark.parametrize("argv,method,params", [
    (["activity", "list", "--target", "lab", "--target-generation", "current", "--source", "qa",
      "--kind", "command", "--state", "active", "--query", "req-", "--since", "10", "--until", "20", "--offset", "3"], "activity.page",
     {"target": "lab", "target_generation": "current", "source": "qa", "kind": "command", "state": "active",
      "query": "req-", "since": 10, "until": 20, "offset": 3, "limit": 25}),
    (["target", "environment", "board"], "target.environment", {"target": "board"}),
    (["target", "check", "board"], "target.check", {"target": "board"}),
    (["target", "inspect-start", "board", "--request-id", "check-1", "--directory", "/tmp"],
     "target.inspect.start", {"target": "board", "directory": "/tmp", "request_id": "check-1"}),
    (["target", "inspect-get", "run-1"], "target.inspect.get", {"id": "run-1"}),
    (["task", "cleanup", "deploy"], "task.cleanup", {"id": "deploy", "apply": False, "expected_plan": None}),
    (["task", "cleanup", "deploy", "--apply", "--expected-plan", "approved"],
     "task.cleanup", {"id": "deploy", "apply": True, "expected_plan": "approved"}),
    (["target", "environment-set", "board", "--profile", "hi1712-openubmc", "--expected-generation", "g",
      "--expected-fingerprint", "f"], "target.environment.set", {"target": "board", "profile": "hi1712-openubmc",
      "expected_target_generation": "g", "expected_target_config_fingerprint": "f"}),
    (["session", "prepare", "s", "--tools", "mdbctl,ipmitool", "--request-id", "p", "--token", "t"],
     "session.prepare", {"id": "s", "tools": ["mdbctl", "ipmitool"], "request_id": "p", "control_token": "t", "timeout": 10}),
    (["session", "prepare-get", "s", "p"], "session.prepare.get", {"id": "s", "request_id": "p"}),
    (["session", "exec", "s", "mdbctl help", "--request-id", "b", "--token", "t", "--prepared-tool", "mdbctl",
      "--prepared-request-id", "p"], "session.exec", {"id": "s", "command": "mdbctl help", "request_id": "b",
      "control_token": "t", "sensitive": False, "timeout": 30, "prepared_request_id": "p", "prepared_tool": "mdbctl"}),
])
def test_environment_cli_forwards_only_requested_action(argv, method, params, fake_client, capsys):
    result = {"state": "partial", "tools": {"mdbctl": {"startup": "verified"}}} if method.startswith("session.prepare") else {"ok": True}
    fake_client.responses = [result]
    assert cli.main(["--json", *argv]) == (1 if result.get("state") == "partial" else 0)
    assert json.loads(capsys.readouterr().out) == result
    assert fake_client.calls == [(method, params)]


@pytest.mark.parametrize("arguments,method,params", [
    (["write", "s", "status", "--token", "t", "--request-id", "once"], "session.write",
     {"id": "s", "data": "status", "control_token": "t", "request_id": "once", "sensitive": False, "newline": False}),
    (["interrupt", "s", "--token", "t", "--request-id", "stop"], "session.interrupt",
     {"id": "s", "control_token": "t", "request_id": "stop"}),
    (["interrupt-get", "s", "stop"], "session.interrupt.get", {"id": "s", "request_id": "stop"}),
    (["input-get", "s", "keys"], "session.input.get", {"id": "s", "request_id": "keys"}),
    (["observe", "terminal-1"], "session.observe", {"id": "terminal-1", "offset": 0, "after_event": 0,
      "wait": 0, "limit": 65536}),
    (["observe", "terminal-1", "--offset", "15", "--after-event", "3", "--wait", "5", "--limit", "4096"],
     "session.observe", {"id": "terminal-1", "offset": 15, "after_event": 3, "wait": 5, "limit": 4096}),
    (["step-observe", "terminal-1", "original-input", "--timeout", "5"], "session.step.observe",
     {"id": "terminal-1", "request_id": "original-input", "timeout": 5}),
    (["wait", "terminal-1", "READY", "--offset", "4", "--normalize"], "session.wait",
     {"id": "terminal-1", "pattern": "READY", "offset": 4, "timeout": 30, "regex": False, "normalize": True}),
    (["step", "terminal-1", "show status", "--request-id", "original-input", "--token", "test-token",
      "--expect", "READY", "--normalize"], "session.step",
     {"id": "terminal-1", "data": "show status", "request_id": "original-input", "control_token": "test-token",
      "pattern": "READY", "timeout": 30, "regex": False, "newline": True, "sensitive": False, "normalize": True}),
])
def test_terminal_cli_observes_explicit_cursors_and_saved_requests(arguments, method, params, fake_client, capsys):
    assert cli.main(["--json", "session", *arguments]) == 0
    assert json.loads(capsys.readouterr().out) == {"ok": True}
    assert fake_client.calls == [(method, params)]


def test_terminal_observation_does_not_invoke_a_task_step(fake_client, capsys):
    assert cli.main(["--json", "session", "observe", "terminal-1", "--task", "ops", "--step-id", "look"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_arguments"
    assert fake_client.calls == []


def test_exec_preserves_shell_text_and_environment(fake_client, capsys):
    command = "printf '%s\\n' '$HOME; literal' && ./check --label='two words'"
    fake_client.responses = [{"id": "op-one", "state": "running"}]
    code = cli.main(["exec", "board", command, "--cwd", "/tmp/work tree", "--env", "FLAGS=a=b c", "--json"])
    assert code == 0
    assert fake_client.calls == [("exec.start", {"target": "board", "command": command,
        "env": {"FLAGS": "a=b c"}, "cwd": "/tmp/work tree"})]
    assert json.loads(capsys.readouterr().out)["id"] == "op-one"


def test_job_script_keeps_multiline_command_and_stable_id(fake_client, capsys, tmp_path):
    script = tmp_path / "部署 test.sh"
    script.write_text("printf 'hello'\nprintf '世界'\n", encoding="utf-8")
    fake_client.responses = [{"job_id": "deploy-42", "state": "running"}]
    assert cli.main(["job", "start", "board", "--script", str(script), "--job-id", "deploy-42", "--json"]) == 0
    assert fake_client.calls[0][1] == {"target": "board", "command": script.read_text(encoding="utf-8"), "env": {}, "job_id": "deploy-42"}
    assert json.loads(capsys.readouterr().out)["job_id"] == "deploy-42"


@pytest.mark.parametrize("jobs", [[], [{"job_id": "previous-run", "state": "failed"}]])
def test_job_list_returns_inventory_without_interpreting_it_as_one_job(fake_client, capsys, jobs):
    fake_client.responses = [jobs]
    assert cli.main(["job", "list", "board", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == jobs
    assert fake_client.calls == [("job.list", {"target": "board"})]


def test_json_pipe_uses_utf8_even_with_legacy_windows_encoding():
    script = (
        "from remote_mng import cli\n"
        "async def dispatch(args): return {'message': '\\u4e2d\\u6587'}\n"
        "cli.dispatch = dispatch\n"
        "raise SystemExit(cli.main(['--json', 'schema']))\n"
    )
    result = subprocess.run([sys.executable, "-c", script], capture_output=True,
                            env={**os.environ, "PYTHONIOENCODING": "cp936"}, check=True)
    assert json.loads(result.stdout.decode("utf-8")) == {"message": "中文"}


def test_secret_input_uses_stdin_and_requires_control_token(fake_client, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("test-passphrase"))
    monkeypatch.setenv("RMG_CONTROL_TOKEN", "lease-one")
    assert cli.main(["session", "write", "session-one", "--data-file", "-", "--sensitive", "--newline", "--json"]) == 0
    assert fake_client.calls == [("session.write", {"id": "session-one", "control_token": "lease-one",
        "data": "test-passphrase", "newline": True, "sensitive": True})]
    assert "test-passphrase" not in capsys.readouterr().out


def test_write_without_control_token_never_sends_input(fake_client, monkeypatch, capsys):
    monkeypatch.delenv("RMG_CONTROL_TOKEN", raising=False)
    assert cli.main(["session", "write", "session-one", "reboot", "--json"]) == 1
    assert fake_client.calls == []
    assert "control" in json.loads(capsys.readouterr().out)["error"]["message"].lower()


def test_wait_requires_explicit_cursor(fake_client, capsys):
    assert cli.main(["session", "wait", "s", "ready>", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_arguments"
    assert fake_client.calls == []


def test_wait_unknown_returns_distinct_code_without_replaying(fake_client, capsys):
    fake_client.responses = [{"id": "op-one", "state": "running"}, {"id": "op-one", "state": "unknown"}]
    assert cli.main(["exec", "board", "./deploy.sh", "--wait", "--json"]) == 2
    assert [method for method, _ in fake_client.calls] == ["exec.start", "operation.get"]
    assert json.loads(capsys.readouterr().out)["state"] == "unknown"


def test_local_wait_timeout_never_cancels_remote_job(fake_client, monkeypatch, capsys):
    fake_client.responses = [{"job_id": "j-one", "state": "running"}]
    ticks = iter([100, 102])
    monkeypatch.setattr(cli, "time", SimpleNamespace(monotonic=lambda: next(ticks, 102)))
    assert cli.main(["job", "start", "board", "./long-task", "--wait", "--wait-timeout", "1", "--json"]) == 124
    output = json.loads(capsys.readouterr().out)
    assert output["state"] == "running"
    assert output["wait_timed_out"] is True
    assert [method for method, _ in fake_client.calls] == ["job.start"]


@pytest.mark.parametrize("argv", [
    ["exec", "board", "reboot", "--wait-timeout", "-1"],
    ["job", "start", "board", "reboot", "--wait-timeout", "-1"],
    ["file", "upload", "board", "local", "/remote", "--wait-timeout", "-1"],
    ["exec", "board", "reboot", "--env", "BAD-NAME=x"],
    ["exec", "board", "reboot", "--env", "NAME_WITHOUT_VALUE"],
])
def test_invalid_flags_do_not_start_remote_mutations(argv, fake_client, capsys):
    assert cli.main([*argv, "--json"]) == 1
    assert fake_client.calls == []
    assert "error" in json.loads(capsys.readouterr().out)


def test_download_resolves_local_path_but_preserves_remote_path(fake_client, tmp_path, capsys):
    output = tmp_path / "new logs.txt"
    fake_client.responses = [{"id": "transfer-one", "state": "running"}]
    assert cli.main(["file", "download", "board", "/tmp/remote logs.txt", str(output), "--protocol", "scp", "--json"]) == 0
    assert fake_client.calls == [("transfer.start", {"target": "board", "direction": "download",
        "local_path": str(output.resolve()), "remote_path": "/tmp/remote logs.txt",
        "protocol": "scp", "overwrite": False, "recursive": False})]
    capsys.readouterr()


def test_target_file_preserves_separate_transfer_config(fake_client, tmp_path, capsys):
    path = tmp_path / "target.json"
    config = {"protocol": "telnet", "host": "board", "shell": "posix",
              "transfer": {"host": "file-host", "port": 2222, "username": "dev"}}
    path.write_text(json.dumps(config), encoding="utf-8")
    assert cli.main(["target", "add", "device", "--file", str(path), "--json"]) == 0
    assert fake_client.calls == [("target.put", {"name": "device", "config": config})]
    capsys.readouterr()


@pytest.mark.parametrize("flags,params", [
    ([], {"name": "board"}),
    (["--preview"], {"name": "board", "dry_run": True}),
    (["--revision", "revision-one", "--plan-id", "reviewed-plan", "--close-sessions", "--acknowledge-unknown"],
     {"name": "board", "expected_revision": "revision-one", "plan_id": "reviewed-plan",
      "close_sessions": True, "acknowledge_unknown": True}),
])
def test_target_remove_cli_preserves_simple_call_and_explicit_review_flags(fake_client, capsys, flags, params):
    fake_client.responses = [{"removed": "board", "history_preserved": True}]
    assert cli.main(["target", "remove", "board", *flags, "--json"]) == 0
    assert fake_client.calls == [("target.remove", params)]
    assert json.loads(capsys.readouterr().out)["history_preserved"] is True


@pytest.mark.parametrize("action", ["status", "stop"])
def test_status_and_stop_do_not_autostart_daemon(action, fake_client, capsys):
    assert cli.main(["server", action, "--json"]) == 0
    assert fake_client.instances == [{"home": None, "autostart": False}]
    capsys.readouterr()


@pytest.mark.parametrize("json_output", [True, False])
def test_submission_error_keeps_recovery_job_id(fake_client, capsys, json_output):
    fake_client.responses = [RemoteError("connection_lost", "Submission acknowledgement was lost",
        {"job_id": "recover-me", "recovery": "Query before retrying"})]
    argv = ["job", "start", "board", "./deploy.sh"] + (["--json"] if json_output else [])
    assert cli.main(argv) == 1
    output = capsys.readouterr()
    if json_output:
        assert json.loads(output.out)["error"]["details"]["job_id"] == "recover-me"
    else:
        assert "recover-me" in output.err


async def test_attach_restores_terminal_and_releases_after_write_failure(fake_client, monkeypatch, capsys):
    entered = []

    class Terminal:
        def __init__(self, line_mode=False):
            pass

        def __enter__(self):
            entered.append("enter")
            return self

        def __exit__(self, *args):
            entered.append("exit")

        def read_available(self):
            return "hello\r"

    monkeypatch.setattr(cli, "_TerminalInput", Terminal)
    fake_client.responses = [
        {"control_token": "lease-one"}, {"ok": True},
        {"data": "ready> ", "next_offset": 7, "state": "open"},
        RemoteError("lease_lost", "Human claimed control"), {"released": True},
    ]
    with pytest.raises(RemoteError, match="Human claimed"):
        await cli.attach(fake_client(), "session-one")
    assert entered == ["enter", "exit"]
    assert ("session.write", {"id": "session-one", "control_token": "lease-one", "data": "hello\r",
                              "newline": False, "raw": True}) in fake_client.calls
    assert fake_client.calls[-1] == ("session.release", {"id": "session-one", "control_token": "lease-one"})
    assert not any(method == "session.close" for method, _ in fake_client.calls)
    capsys.readouterr()


async def test_nonterminal_attach_cannot_revoke_existing_writer(fake_client, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("test"))
    with pytest.raises(RemoteError, match="interactive terminal.*session observe"):
        await cli.attach(fake_client(), "session-one", force=True)
    assert fake_client.calls == []


def test_windows_attach_combines_utf16_code_units_across_keyboard_polls(monkeypatch):
    pending = ["中", "\ud83d"]
    monkeypatch.setattr(cli, "os", SimpleNamespace(name="nt"))
    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(kbhit=lambda: bool(pending), getwch=lambda: pending.pop(0)))
    terminal = cli._TerminalInput()
    assert terminal.read_available() == "中"
    assert terminal.read_available() == ""
    pending.extend(["\ude42", "\x00", "H", "\r"])
    assert terminal.read_available() == "🙂\x1b[A\r"


async def test_mcp_exposes_typed_explicit_tools_and_ownership_contract(fake_client):
    server = mcp_server.create_server("test-home")
    tools = {tool.name: tool for tool in await server.list_tools()}
    assert {"job_start", "job_status", "job_logs", "helper_install", "session_write", "session_wait",
            "file_upload", "file_download", "target_list"} <= tools.keys()
    assert "action" not in tools["session_write"].input_schema["properties"]
    assert "control_token" in tools["session_write"].input_schema["required"]
    assert "offset" in tools["session_wait"].input_schema["required"]
    assert tools["session_read"].annotations.read_only_hint is True
    assert tools["job_start"].annotations.destructive_hint is True
    assert fake_client.calls == []  # Listing tools does not connect to a target.


async def test_mcp_task_and_history_paging_use_readonly_shared_methods(fake_client):
    server = mcp_server.create_server()
    await server.call_tool("task_get", {"id": "task-1", "step_id": "step-201"})
    await server.call_tool("test_list", {"query": "older-record", "state": "completed", "cursor": 42})
    assert fake_client.calls[-2:] == [
        ("task.get", {"id": "task-1", "offset": 0, "limit": 200, "step_id": "step-201"}),
        ("test.list", {"limit": 100, "cursor": 42, "query": "older-record", "state": "completed"}),
    ]


async def test_mcp_terminal_observation_is_read_only_and_uses_explicit_cursors(fake_client):
    server = mcp_server.create_server()
    tools = {tool.name: tool for tool in await server.list_tools()}
    for name in ("session_observe", "session_step_observe"):
        assert tools[name].annotations.read_only_hint is True
        assert "control_token" not in tools[name].input_schema["properties"]
    await server.call_tool("session_observe", {"id": "terminal-1", "offset": 42, "after_event": 7, "wait": 8})
    await server.call_tool("session_step_observe", {"id": "terminal-1", "request_id": "original-input"})
    await server.call_tool("session_wait", {"id": "terminal-1", "offset": 42, "pattern": "READY", "normalize": True})
    assert fake_client.calls == [
        ("session.observe", {"id": "terminal-1", "offset": 42, "after_event": 7, "wait": 8, "limit": 65536}),
        ("session.step.observe", {"id": "terminal-1", "request_id": "original-input", "timeout": 0}),
        ("session.wait", {"id": "terminal-1", "offset": 42, "pattern": "READY", "timeout": 30,
                           "regex": False, "normalize": True}),
    ]


async def test_mcp_target_remove_schema_exposes_reviewed_deletion_without_required_flags(fake_client):
    server = mcp_server.create_server()
    tool = next(tool for tool in await server.list_tools() if tool.name == "target_remove")
    assert tool.input_schema["required"] == ["name"]
    properties = tool.input_schema["properties"]
    assert {"dry_run", "expected_revision", "plan_id", "close_sessions", "acknowledge_unknown"} <= properties.keys()
    for field in ("dry_run", "close_sessions", "acknowledge_unknown"):
        assert properties[field]["type"] == "boolean"
        assert properties[field]["default"] is False
    for field in ("expected_revision", "plan_id"):
        assert {choice["type"] for choice in properties[field]["anyOf"]} == {"string", "null"}
    assert tool.annotations.destructive_hint is True
    assert fake_client.calls == []


@pytest.mark.parametrize("arguments,forwarded", [
    ({"name": "board"}, {"name": "board"}),
    ({"name": "board", "dry_run": True}, {"name": "board", "dry_run": True}),
    ({"name": "board", "dry_run": False, "expected_revision": "revision-one", "plan_id": "reviewed-plan",
      "close_sessions": True, "acknowledge_unknown": True},
     {"name": "board", "expected_revision": "revision-one", "plan_id": "reviewed-plan",
      "close_sessions": True, "acknowledge_unknown": True}),
])
async def test_mcp_target_remove_forwards_only_explicit_deletion_options(fake_client, arguments, forwarded):
    fake_client.responses = [{"history_preserved": True}]
    result = await mcp_server.create_server().call_tool("target_remove", arguments)
    assert fake_client.calls == [("target.remove", forwarded)]
    assert result.is_error is False
    assert result.structured_content == {"history_preserved": True}


@pytest.mark.parametrize("args,packet,method", [
    (["preview", "create", "--context-stdin"], {"goal": "写草稿", "refs": {}}, "preview"),
    (["start", "p", "--request-id", "-", "--confirm"], {"request_id": "private-example"}, "start"),
    (["lookup", "-"], {"request_id": "private-example"}, "lookup"),
    (["lookup", "--request-id-stdin"], {"request_id": "private-example"}, "lookup"),
    (["get", "r", "--owner=-"], {"owner": "private-example"}, "get"),
    (["get", "r", "--owner", "-"], {"owner": "private-example"}, "get"),
    (["input", "r", "--owner", "-", "--file", "-", "--input-id", "input-example-001", "--confirm"],
     {"owner": "private-example", "data": "已确认"}, "input"),
])
def test_private_agent_inputs_use_stdin_and_never_start_manager(args, packet, method, fake_client, monkeypatch, capsys):
    import io
    import sys
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(packet, ensure_ascii=False)))
    assert cli.main(["--json", "--no-autostart", "agent", "run", *args]) == 0
    assert fake_client.instances[0]["autostart"] is False
    [(action, params)] = fake_client.calls
    assert action == "agent.run." + method
    assert all(params[k] == value for k, value in packet.items())
    assert "private-example" not in capsys.readouterr().out


def test_device_list_identity_opt_in_cli(fake_client):
    assert cli.main(["--json", "target", "list"]) == 0
    assert cli.main(["--json", "target", "list", "--with-identity"]) == 0
    assert fake_client.calls == [("target.list", {}), ("target.list", {"with_identity": True})]


async def test_device_list_identity_opt_in_mcp(fake_client):
    server = mcp_server.create_server()
    result = await server.call_tool("target_list", {"with_identity": True})
    assert not result.is_error
    assert fake_client.calls == [("target.list", {"with_identity": True})]


def test_job_cli_pins_both_reviewed_device_fields(fake_client):
    assert cli.main(["--json", "job", "cancel", "board", "job1",
                     "--expected-generation", "g", "--expected-fingerprint", "f"]) == 0
    assert fake_client.calls == [("job.cancel", {"target": "board", "job_id": "job1",
        "expected_target_generation": "g", "expected_target_config_fingerprint": "f"})]


async def test_mcp_pinned_job_read_is_forwarded(fake_client):
    server = mcp_server.create_server()
    params = {"target": "board", "job_id": "job1",
              "expected_target_generation": "g", "expected_target_config_fingerprint": "f"}
    result = await server.call_tool("job_status", params)
    assert not result.is_error
    assert fake_client.calls == [("job.status", params)]


async def test_mcp_job_start_and_output_are_structured(fake_client):
    fake_client.responses = [{"job_id": "job-one", "state": "running"}]
    server = mcp_server.create_server()
    result = await server.call_tool("job_start", {"target": "board", "command": "./build", "job_id": "job-one"})
    assert fake_client.calls == [("job.start", {"target": "board", "command": "./build", "job_id": "job-one"})]
    assert result.structured_content == {"job_id": "job-one", "state": "running"}
    assert result.is_error is False


async def test_mcp_monitoring_shares_config_history_and_no_implicit_sampling(fake_client):
    server = mcp_server.create_server()
    tools = {tool.name: tool for tool in await server.list_tools()}
    assert {"monitor_status", "monitor_refresh", "monitor_events", "monitor_configure"} <= tools.keys()
    assert tools["monitor_status"].annotations.read_only_hint is True
    assert fake_client.calls == []
    fake_client.responses = [{"stale": True, "snapshot": {}}]
    result = await server.call_tool("monitor_status", {"target": "board"})
    assert fake_client.calls == [("monitor.status", {"target": "board"})]
    assert result.structured_content["stale"] is True


async def test_mcp_expected_failure_preserves_recovery_details(fake_client):
    from mcp.server.mcpserver.exceptions import ToolError
    fake_client.responses = [RemoteError("connection_lost", "Lost acknowledgement", {"job_id": "recover-me"})]
    server = mcp_server.create_server()
    with pytest.raises(ToolError, match="recover-me"):
        await server.call_tool("job_start", {"target": "board", "command": "./deploy"})


async def test_real_mcp_stdio_initialize_list_and_query(tmp_path):
    """Exercise the installed SDK, actual console module, JSON-RPC and daemon startup."""
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client
    from remote_mng.client import Client

    home = tmp_path / "mcp-state"
    params = StdioServerParameters(command=sys.executable,
        args=["-m", "remote_mng", "--home", str(home), "mcp"],
        cwd=str(Path(__file__).resolve().parents[1]),
        env={"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")})
    try:
        async with asyncio.timeout(30):
            async with stdio_client(params) as streams:
                async with ClientSession(*streams) as session:
                    initialized = await session.initialize()
                    assert initialized.server_info.name == "remote-mng"
                    tools = await session.list_tools()
                    assert "session_write" in {tool.name for tool in tools.tools}
                    result = await session.call_tool("target_list", {})
                    if result.is_error:
                        # Windows MCP hosts can kill descendants on disconnect;
                        # this adapter requires an independently started daemon.
                        error_text = result.content[0].text
                        # The SDK prepends "Error executing tool <name>:" to an
                        # anticipated ToolError while retaining our JSON payload.
                        error = json.loads(error_text[error_text.index("{"):])
                        assert sys.platform == "win32"
                        assert error["code"] == "daemon_not_running"
                        assert "server start" in json.dumps(error)
                    else:
                        listed = json.loads(result.content[0].text)
                        assert listed == {"targets": []}
        if not result.is_error:
            status = await Client(home=home, autostart=False).call("server.status", {})
            assert status["running"] is True
    finally:
        try:
            await Client(home=home, autostart=False).call("server.stop", {})
        except RemoteError:
            pass


async def _run_cli(home: Path, *arguments: str) -> tuple[int, dict | list]:
    process = await asyncio.create_subprocess_exec(sys.executable, "-m", "remote_mng",
        "--home", str(home), "--json", *arguments,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=30)
    assert stdout, stderr.decode("utf-8", errors="replace")
    return process.returncode, json.loads(stdout.decode("utf-8"))


async def _wait_stopped(client, timeout: float = 10) -> None:
    async with asyncio.timeout(timeout):
        while await client.healthy(client.info()):
            await asyncio.sleep(0.05)


async def test_real_cli_daemon_persistence_and_shutdown(tmp_path):
    from remote_mng.client import Client
    home = tmp_path / "CLI state with spaces"
    client = Client(home=home, autostart=False)
    try:
        code, status = await _run_cli(home, "server", "status")
        assert code == 1
        assert status["error"]["code"] == "daemon_not_running"
        code, started = await _run_cli(home, "server", "start")
        assert code == 0 and started["running"] is True
        original_pid = started["pid"]
        code, _ = await _run_cli(home, "target", "add", "persisted", "--host", "127.0.0.1", "--port", "22222", "--username", "test")
        assert code == 0
        code, targets = await _run_cli(home, "target", "list")
        assert code == 0
        assert any(item["name"] == "persisted" for item in targets)
        code, _ = await _run_cli(home, "server", "stop")
        assert code == 0
        await _wait_stopped(client)
        code, restarted = await _run_cli(home, "server", "start")
        assert code == 0
        assert restarted["pid"] != original_pid
        code, targets = await _run_cli(home, "target", "list")
        assert code == 0
        assert any(item["name"] == "persisted" and item["config"]["host"] == "127.0.0.1" for item in targets)
    finally:
        if await client.healthy(client.info()):
            await client.call("server.stop", {})
            await _wait_stopped(client)


async def test_real_cli_observes_browser_terminal_and_handoff_without_sending_input(tmp_path, ssh_target):  # noqa: F811
    from urllib.parse import parse_qs, urlsplit

    import aiohttp

    from remote_mng.client import Client

    home = tmp_path / "shared-terminal-cli"
    client = Client(home=home, autostart=False)
    fixture, _ = ssh_target
    try:
        code, _ = await _run_cli(home, "server", "start")
        assert code == 0
        await client.call("target.put", {"name": "browser-board", "config": fixture})
        binding = await client.call("target.environment", {"target": "browser-board"})
        location = urlsplit((await client.call("server.ui", {}))["url"])
        origin = f"{location.scheme}://{location.netloc}"
        headers = {"Origin": origin, "Authorization": "Bearer " + parse_qs(location.fragment)["token"][0],
                   "X-RMG-Controller": "terminal-cli-fixture"}
        async with aiohttp.ClientSession(headers=headers) as browser:
            async def post(path, data):
                async with browser.post(origin + "/ui/api/" + path, json=data) as response:
                    assert response.status == 200
                    return (await response.json())["result"]

            opened = await post("sessions/open", {"target": "browser-board", "request_id": "browser-open",
                "expected_target_generation": binding["target_generation"],
                "expected_target_config_fingerprint": binding["target_config_fingerprint"]})
            session_id = opened["id"]
            code, found = await _run_cli(home, "session", "page", "--query", "browser-board")
            assert code == 0 and [item["id"] for item in found["active"]] == [session_id]
            assert found["active"][0]["created_by"]["kind"] == "console"
            code, initial = await _run_cli(home, "session", "observe", session_id)
            assert code == 0 and initial["session"]["controller"].startswith("developer:")
            assert "control_token" not in initial["session"] and "data_base64" not in initial["output"]

            marker = "human-input-observed-once"
            await post(f"sessions/{session_id}/write", {"data": marker, "request_id": "browser-input",
                "pattern": marker, "timeout": 2})
            code, observed = await _run_cli(home, "session", "observe", session_id,
                "--offset", str(initial["output"]["next_offset"]), "--after-event", str(initial["next_event"]))
            assert code == 0 and marker in observed["output"]["data"]
            assert [event["request_id"] for event in observed["events"] if event["kind"] == "input"] == ["browser-input"]
            assert observed["session"]["controller"] == initial["session"]["controller"]
            code, snapshot = await _run_cli(home, "look")
            assert code == 0 and snapshot["session_id"] == session_id and marker in snapshot["output"]["text"]
            assert snapshot["input_owner"] == "console" and "terminal-cli-fixture" not in str(snapshot)
            assert (await client.call("session.get", {"id": session_id}))["control_changed_at"] == opened["control_changed_at"]
            code, original = await _run_cli(home, "session", "step-observe", session_id, "browser-input")
            assert code == 0 and original["written"] is True

            await post(f"sessions/{session_id}/release", {})
            code, handoff = await _run_cli(home, "session", "observe", session_id,
                "--offset", str(observed["output"]["next_offset"]), "--after-event", str(observed["next_event"]))
            assert code == 0 and handoff["session"]["control_state"] == "unclaimed"
            assert [event["kind"] for event in handoff["events"]] == ["release"]
            assert marker not in handoff["output"]["data"]
    finally:
        if await client.healthy(client.info()):
            await client.call("server.stop", {})
            await _wait_stopped(client)


async def test_real_cli_device_groups_share_manager_and_preserve_target_identity(tmp_path):
    from remote_mng.client import Client

    home = tmp_path / "groups-cli"
    client = Client(home=home, autostart=False)
    try:
        code, _ = await _run_cli(home, "target", "add", "board", "--host", "127.0.0.1")
        assert code == 0
        code, targets_before = await _run_cli(home, "target", "list")
        assert code == 0
        code, board = await _run_cli(home, "target", "environment", "board")
        assert code == 0
        generation = board["target_generation"]
        code, groups = await _run_cli(home, "target", "group", "list")
        assert code == 0 and groups["groups"] == [] and groups["members"] == {}

        reviewed = str(groups["revision"])
        code, created = await _run_cli(home, "target", "group", "create", "测试板", "--revision", reviewed,
                                       "--target", "board", generation)
        assert code == 0
        group_id = created["groups"][0]["id"]
        snapshot = await client.call("console.call", {"action": "device_group.list", "params": {}})
        assert snapshot["groups"] == [{"id": group_id, "name": "测试板"}]
        assert snapshot["members"] == {"board": group_id}
        assert await _run_cli(home, "target", "list") == (0, targets_before)
        code, current = await _run_cli(home, "target", "environment", "board")
        assert code == 0
        assert current["target_generation"] == generation
        assert current["target_config_fingerprint"] == board["target_config_fingerprint"]

        code, refused = await _run_cli(home, "target", "group", "dissolve", group_id, "--revision", reviewed)
        assert code != 0 and refused.get("error")
        assert await _run_cli(home, "target", "group", "list") == (0, snapshot)
        code, dissolved = await _run_cli(home, "target", "group", "dissolve", group_id,
                                         "--revision", str(snapshot["revision"]))
        assert code == 0 and dissolved["groups"] == [] and dissolved["members"] == {}
        assert await _run_cli(home, "target", "list") == (0, targets_before)
    finally:
        if await client.healthy(client.info()):
            await client.call("server.stop", {})
            await _wait_stopped(client)


async def test_independently_started_daemon_survives_mcp_exit(tmp_path):
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client
    from remote_mng.client import Client
    home = tmp_path / "shared-cli-mcp"
    client = Client(home=home, autostart=False)
    code, started = await _run_cli(home, "server", "start")
    assert code == 0
    params = StdioServerParameters(command=sys.executable,
        args=["-m", "remote_mng", "--home", str(home), "mcp"],
        cwd=str(Path(__file__).resolve().parents[1]),
        env={"PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")})
    try:
        async with asyncio.timeout(30):
            async with stdio_client(params) as streams:
                async with ClientSession(*streams) as session:
                    await session.initialize()
                    result = await session.call_tool("target_put", {"name": "from-mcp", "config": {"host": "127.0.0.1"}})
                    assert result.is_error is False
        status = await client.call("server.status", {})
        assert status["pid"] == started["pid"]
        code, targets = await _run_cli(home, "target", "list")
        assert code == 0
        assert any(item["name"] == "from-mcp" for item in targets)
    finally:
        if await client.healthy(client.info()):
            await client.call("server.stop", {})
            await _wait_stopped(client)

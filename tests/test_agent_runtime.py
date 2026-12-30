"""Lifecycle, trusted launch boundaries and provider-specific answer formats."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import secrets
import sys

from aiohttp import web
import pytest

from remote_mng import agent_reply
from remote_mng.agent_profiles import Profiles, child_environment, inspect_command, mode_arguments
from remote_mng.agent_runs import Run, _exit_error, prepare
from remote_mng.core import Manager
from remote_mng.dashboard import install_dashboard
from remote_mng.errors import RemoteError


async def test_remote_web_console_never_mounts_process_routes(tmp_path):
    app = web.Application()
    mgr = Manager(tmp_path)
    try:
        install_dashboard(app, mgr, None, lambda: {}, web_console=object())
    finally:
        await mgr.close()
    paths = [route.resource.canonical for route in app.router.routes()]
    assert "/ui/api/agent-integrations" in paths
    assert not any(path.startswith(("/ui/api/agent-runs", "/ui/api/agent-cli")) for path in paths)


def test_claude_only_matches_completed_answer_to_this_delivery(tmp_path):
    session = secrets.token_hex(16)
    transcript = tmp_path / "projects" / "-demo" / (session + ".jsonl")
    transcript.parent.mkdir(parents=True)
    work = Path("/demo")
    event = dict(sessionId=session, cwd=str(work))
    user = dict(event, type="user", message={"content": "previous question"})
    answer = dict(event, type="assistant", message={
        "stop_reason": "end_turn", "content": [{"type": "text", "text": "expected response"}]})
    def read(*lines):
        transcript.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf8")
        return agent_reply.claude_message(tmp_path, work, session, "new question")
    current = dict(user, message={"content": "new question"})
    for other in (dict(answer, sessionId="other"), dict(answer, cwd="other"), dict(answer, isSidechain=True),
                  {**answer, "message": {**answer["message"], "stop_reason": "tool_use"}}):
        assert not read(user, answer, current, other)
    assert not read(current, user, answer)
    assert read(user, answer, current, answer) == "expected response"


@pytest.mark.parametrize("bad", [
    "{}", "not-json", '{"kind":"analysis","kind":"draft"}',
    '{"kind":"analysis","text":NaN}', '{}{}', '[]', '{"kind":"analysis","text":"\\ud800"}',
])
def test_invalid_return_is_never_submitted(tmp_path, monkeypatch, bad):
    task = secrets.token_hex(16)
    for k, v in agent_reply.channel_env(tmp_path, task).items():
        monkeypatch.setenv(k, v)
    path = tmp_path / "bad"
    path.write_text(bad, encoding="utf8")
    with pytest.raises(RemoteError):
        agent_reply.submit(task, path)
    assert not (tmp_path / "result.json").exists()


def test_submit_publishes_once_and_rejects_foreign_run(tmp_path, monkeypatch):
    task = secrets.token_hex(16)
    for k, v in agent_reply.channel_env(tmp_path, task).items():
        monkeypatch.setenv(k, v)
    response = {"kind": "analysis", "text": "核对运行记录"}
    path = tmp_path / "answer.json"
    path.write_text(json.dumps(response), encoding="utf8")
    with pytest.raises(RemoteError, match="当前"):
        agent_reply.submit("another", path)
    assert agent_reply.submit(task, path)["awaiting_validation"]
    path.write_text(json.dumps({**response, "text": "replaced"}), encoding="utf8")
    with pytest.raises(RemoteError, match="重复"):
        agent_reply.submit(task, path)
    assert agent_reply.submitted(tmp_path) == response


def test_auto_select_only_an_unambiguous_program_and_never_replace_a_missing_default(tmp_path, monkeypatch):
    profiles = Profiles(tmp_path)
    stored = {"profiles": {}, "default_id": ""}
    monkeypatch.setattr(profiles, "_read", lambda: stored)
    available = {"claude"}
    monkeypatch.setattr(profiles, "resolve", lambda key, data: dict(id=key, available=key in available))
    catalog = profiles.list()
    assert catalog["suggested_id"] == "claude" and not catalog["default_id"]
    available.add("codex")
    assert not profiles.list()["suggested_id"]
    stored["default_id"] = "codex"
    assert profiles.list()["suggested_id"] == "codex"
    available.remove("codex")
    assert not profiles.list()["suggested_id"]
    assert profiles.list()["default_id"] == "codex"


def test_provider_arguments_are_explicit_and_secrets_not_inherited(tmp_path, monkeypatch):
    monkeypatch.setenv("RMG_HOME", "private")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "synthetic")
    monkeypatch.setenv("OTHER_SECRET", "synthetic")
    profiles = Profiles(tmp_path)
    for p in profiles.list()["profiles"]:
        argv = mode_arguments(p, "batch")
        assert not {"--dangerously-skip-permissions", "--yolo"}.intersection(argv)
        if p["id"] == "claude":
            assert "--strict-mcp-config" in argv and argv[argv.index("--tools") + 1] == ""
            assert "-p" not in mode_arguments(p, "interactive")
        else:
            assert "read-only" in argv and "read-only" in mode_arguments(p, "interactive")
        env = child_environment(p)
        assert "RMG_HOME" not in env and "OTHER_SECRET" not in env
        assert ("CLAUDE_CODE_OAUTH_TOKEN" in env) == (p["id"] == "claude")
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in child_environment({})
    for name in ["--token secret", "--api-key private", "| sh", "; echo", "&& other"]:
        with pytest.raises(RemoteError):
            inspect_command("agent " + name)


@pytest.mark.parametrize(("detail", "reason"), [
    ("API Error: account (example) lacks a valid subscription", "订阅"),
    ("Error: /login required example", "登录"),
    ("unknown option example", "参数"),
])
def test_recovery_messages_do_not_echo_provider_diagnostics(detail, reason):
    assert reason in _exit_error(1, detail)
    assert "example" not in _exit_error(1, detail)


async def test_timeout_reaps_process_and_revokes_previous_verification(tmp_path):
    registry = Profiles(tmp_path)
    script = tmp_path / "agent.py"
    script.write_text('import time\nprint("ready", flush=True)\ntime.sleep(120)', encoding="utf8")
    command = f'"{sys.executable}" "{script}"'
    info = inspect_command(command)
    profile = registry.change("save", dict(command=command, mode="batch", confirmed=True, name="slow",
                                            timeout=5, fingerprint=info["fingerprint"]))["profile"]
    registry.verified.add((profile["signature"], "batch"))
    plan = await prepare(None, registry, {"profile_id": profile["id"], "intent": "test"})
    run = Run(plan, secrets.token_hex(16), registry)
    run.job = asyncio.create_task(run.run())
    await asyncio.wait_for(run.job, timeout=12)
    assert run.state == "failed" and "超时" in run.error and "ready" in run.output
    assert not registry.resolve(profile["id"])["verified"]
    assert not run.reply_dir.exists() and not run.result and run.proc is None

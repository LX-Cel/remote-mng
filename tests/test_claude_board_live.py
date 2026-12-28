"""Test the project launcher on loopback. Real Claude Code is an additional opt-in.

Run scripts/run_tests.py -s -q tests/test_claude_board_live.py with
RMG_LIVE_CLAUDE=1 and a working provider environment for 'claude -p'.
Only the isolated fixture project and simulated receipts go to Claude.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import shutil
import sys

import pytest
from aiohttp import web

from remote_mng import board_actions, dashboard, skill_install
from remote_mng.client import Client
from remote_mng.config import atomic_json
from remote_mng.daemon import run as serve
from remote_mng.demo import definition
from remote_mng.demo_devices import devices
from remote_mng.testing_simulator import CTPSimulator

async def _project_launcher(project, home, profile):
    """Exercise the very same no-dashboard fixture on CI without a model or account."""
    env = {**os.environ, "RMG_HOME": str(home), "CLAUDE_CONFIG_DIR": str(profile),
           "RMG_CLI": str(Path(sys.executable).parent / "rmg"), "RMG_SKILL_HOME": str(profile / "skill-cache")}

    async def call(*args, expected_exit=0):
        proc = await asyncio.create_subprocess_exec(
            "bash", ".claude/skills/remote-mng/scripts/rmg.sh", "--json", "--no-autostart", *args,
            cwd=project, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), 90)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        assert proc.returncode == expected_exit, f"Unexpected exit for {args[0]} {args[1]}"
        return json.loads(stdout)

    bind = ["project", "bind", "--suite", "smoke", "--target", "board-a", "--binding", "buildhost=demo-build",
            "--binding", "loader=demo-loader", "--binding", "tester=sim-ssh"]
    preview = await call(*bind)
    assert preview["state"] == "preview" and preview["target"] == "board-a" and not preview["replaces"]
    assert preview["devices"] == {"buildhost": "demo-build", "loader": "demo-loader", "tester": "sim-ssh"}
    assert (await call(*bind, "--review-token", preview["review_token"]))["state"] == "bound"
    receipts = []
    for suite in ("smoke", "stale"):
        rid = "project-skill-" + suite
        code = 0 if suite == "smoke" else 1
        result = await call("verify", "run", "--suite", suite, "--target", "board-a", "--request-id", rid,
                            "--wait", "60", expected_exit=code)
        recovered = await call("verify", "resume", "--request-id", rid, "--wait", "0", expected_exit=code)
        report = await call("verify", "report", result["id"], expected_exit=code)
        assert result["verdict"] == recovered["verdict"] == report["verdict"] == ("pass" if code == 0 else "fail")
        assert result["id"] == recovered["id"] == report["id"]
        assert result["evidence"] == recovered["evidence"] == report["evidence"]
        receipts.append(report)
    return json.dumps(receipts)


async def _claude(project, home, profile):
    env = {**os.environ, "CLAUDE_CONFIG_DIR": str(profile), "RMG_HOME": str(home),
           "RMG_SKILL_HOME": str(profile / "skill-cache"), "RMG_INSTALL_ROOT": str(profile / "install"),
           "RMG_CLI": str(Path(shutil.which("rmg")).resolve()), "DISABLE_AUTOUPDATER": "1"}
    prompt = (
        "请调用项目里的 remote-mng Skill。已授权在回环模拟板 board-a 上依次完成 smoke 和 stale 两套上板验证，"
        "包括构建、覆盖模拟包、加载、核对运行版本并按条件跑 TI。每套只提交一次，不得重试写操作。"
        "stale 已绑定，smoke 首次使用。请先通过项目 Skill 的 project bind 预览 smoke，核对后保存本机绑定。"
        "已确认这三台模拟设备，角色为 buildhost=demo-build、loader=demo-loader、tester=sim-ssh。"
        "只允许通过项目 Skill 的 scripts/rmg.sh 入口调用，当前目录就是项目根，"
        "只用 Bash 和 Skill，每次 Bash 只执行一个入口命令，不拼接命令，不开控制台，不改其他配置，不下载程序。"
        "最后逐项给出运行编号、实际版本、是否执行 TI、判定和可用的 TI 证据编号。"
    )
    proc = await asyncio.create_subprocess_exec(
        "claude", "-p", prompt, "--output-format", "stream-json", "--verbose", "--no-session-persistence",
        "--strict-mcp-config", "--setting-sources", "project", "--tools", "Skill,Bash",
        "--permission-mode", "dontAsk", "--allowedTools", "Skill(remote-mng)",
        "Bash(bash *rmg.sh --version)", "Bash(bash *rmg.sh --json verify *)", "Bash(bash *rmg.sh --json project context*)",
        "Bash(bash *rmg.sh --json project bind *)", "Read(./.claude/skills/remote-mng/references/boards.md)",
        cwd=project, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=2**20)
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=300)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    events = [json.loads(line) for line in stdout.splitlines() if line.startswith(b"{")]
    tools = [part for row in events if row.get("type") == "assistant"
             for part in row["message"]["content"] if part.get("type") == "tool_use"]
    result = next((row for row in reversed(events) if row.get("type") == "result"), {})
    if proc.returncode:
        terms = ("authentication", "log in", "not logged", "api key", "unauthorized", "401", "403", "404",
                 "invalid", "400", "429", "rate limit", "model", "500", "502", "503", "timeout", "connection",
                 "proxy", "network", "overloaded", "credit", "balance", "account", "locked", "permission")
        message = str(result.get("result", "")).casefold()
        print(json.dumps({"failure_categories": [term for term in terms if term in message],
                          "provider_configured": "ANTHROPIC_BASE_URL" in env}))
    names = [part["name"] for part in tools]
    print(json.dumps({"tool_calls": names, "status": result.get("subtype"), "exit": proc.returncode,
                      "denied_tools": len(result.get("permission_denials", [])),
                      "skill_listed": any("remote-mng" in row.get("skills", []) for row in events)}))
    if proc.returncode or result.get("is_error") or "Skill" not in names or "Bash" not in names:
        pytest.fail("The real Claude process did not successfully use both Skill and Bash")
    if not any(part["name"] == "Skill" and part["input"].get("skill") == "remote-mng" for part in tools):
        pytest.fail("Project Skill was not invoked")
    commands = [p["input"]["command"] for p in tools if p["name"] == "Bash"]
    print(json.dumps({"actions": [[term for term in ("rmg.sh", "version", "verify run", "context", "resume",
          "report", "stale", "smoke", "pwd", "ls ", "cat ", "which", "python", "echo ", "ui ", "--help")
          if term in cmd] for cmd in commands]}))
    if any("rmg.sh" not in cmd for cmd in commands if "verify run" in cmd):
        pytest.fail("Claude bypassed the Skill launcher for board verification")
    return result["result"]


@pytest.mark.parametrize("agent", [
    pytest.param(_project_launcher, id="project-skill",
                 marks=pytest.mark.skipif(os.name != "posix" or not shutil.which("bash"), reason="POSIX Skill launcher")),
    pytest.param(_claude, id="claude-code", marks=pytest.mark.skipif(
        os.environ.get("RMG_LIVE_CLAUDE") != "1", reason="requires explicit live Claude opt-in")),
])
async def test_claude_board_without_console(tmp_path, monkeypatch, agent):
    home, project, profile = (tmp_path / name for name in ("state", "sample", "profile"))
    for directory in (home, project, profile):
        directory.mkdir(mode=0o700)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(profile))
    monkeypatch.setenv("RMG_HOME", str(home))
    monkeypatch.setenv("RMG_INSTALL_ROOT", str(tmp_path / "install"))
    skill_install.project_skill("install", project, home=home)
    ui, methods = [], []

    @web.middleware
    async def audit(request, handler):
        if request.path != "/rpc":
            ui.append("http")
        else:
            method = (await request.json()).get("method", "")
            methods.append(method)
            if method.startswith(("server.ui", "console.")):
                ui.append("console")
        return await handler(request)

    # Keep the normal RPC server, deliberately omit the entire dashboard.
    monkeypatch.setattr(dashboard, "install_dashboard", lambda app, *_, **_options: app.middlewares.append(audit))
    simulator = CTPSimulator(tmp_path / "testing")
    async with devices(tmp_path / "devices") as targets:
        await simulator.start()
        config = simulator.document()
        config["targets"].update(targets)
        atomic_json(home / "config.json", config)
        client = Client(home=home, autostart=False)
        server = asyncio.create_task(serve(home))
        try:
            async with asyncio.timeout(30):
                while not client.info():
                    if server.done():
                        await server
                    await asyncio.sleep(.05)
            for suite in ("smoke", "stale"):
                await board_actions.save_recipe(client.call, str(project), suite, definition=definition(suite == "stale"))
                if suite == "smoke":
                    continue
                params = {"project": str(project), "suite": suite, "target": "board-a", "settings": {"bindings": {
                    "buildhost": "demo-build", "loader": "demo-loader", "tester": "sim-ssh"}}}
                preview = await client.call("project.bind", params)
                await client.call("project.bind", {**params, "review_token": preview["review_token"]})
            assert (await client.call("workflow.runs", {}))["total"] == 0
            methods.clear()
            response = await agent(project, home, profile)
            print(json.dumps({"ui_requests": len(ui), "binding_calls": methods.count("project.bind"),
                              "starts": methods.count("verify.start"),
                              "reports": methods.count("workbench.report")}))
            assert not ui and methods.count("verify.start") == 2 and methods.count("project.bind") >= 2
            history = await client.call("workflow.runs", {})
            assert history["total"] == 2
            for row in history["runs"]:
                receipt = await board_actions.observe(client.call, row["id"])
                steps = {step["id"]: step for step in receipt["evidence"]}
                assert steps["send"]["sha256"] == steps["build"]["sha256"]
                assert steps["send"]["verification"] == "sha256" and steps["load"]["exit_code"] == 0
                version = steps["verify"]["version_id"]
                if row["id"] not in response or version not in response:
                    pytest.fail("The agent omitted an original run ID or observed board version")
                test = steps["test"]
                if receipt["verification"]["suite"] == "smoke":
                    assert receipt["verdict"] == "pass" and test["test_run_id"] in response
                    assert version == "demo-v2" and test["verdict"] == "pass"
                else:
                    assert receipt["verdict"] == "fail" and test["state"] == "skipped"
                    assert version == "demo-v1" and "test_run_id" not in test
                print(json.dumps({"suite": receipt["verification"]["suite"], "id": row["id"], "version": version,
                                  "verdict": receipt["verdict"], "transfer": steps["send"]["verification"],
                                  "test": test["state"], "test_run_id": test.get("test_run_id")}))
        finally:
            server.cancel()
            await asyncio.gather(server, return_exceptions=True)
            await simulator.close()

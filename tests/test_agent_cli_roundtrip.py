"""Real loopback console, local subprocesses and the CLI reply path, without a model."""
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import secrets
import shutil
import sys

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from remote_mng.core import Manager
from remote_mng.dashboard import install_dashboard


@pytest.fixture
async def api(tmp_path, monkeypatch):
    home = tmp_path / "manager"
    monkeypatch.setenv("RMG_HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    manager = Manager(home)
    try:
        async with dashboard(manager) as call:
            yield call
    finally:
        await manager.close()


@asynccontextmanager
async def dashboard(manager):
    token = secrets.token_hex(32)
    app = web.Application()
    install_dashboard(app, manager, token, lambda: {})
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        async def call(path, body=None, *, denied=False, authorized=True, origin=True):
            headers = {}
            if authorized:
                headers["Authorization"] = "Bearer " + token
            if origin:
                headers["Origin"] = str(client.make_url("/")).rstrip("/")
            async with client.request("GET" if body is None else "POST", "/ui/api/" + path,
                                      headers=headers, json=body) as response:
                value = await response.json()
                if denied:
                    assert 400 <= response.status < 500 and not value["ok"]
                    return value["error"]
                assert response.status == 200 and value["ok"], value.get("error")
                return value["result"]
        yield call


@pytest.fixture
def command(tmp_path):
    source = Path(__file__).resolve().parents[1] / "scripts" / "fixtures" / "codeagent.py"
    script = tmp_path / "内部工具 codeagent.py"
    shutil.copyfile(source, script)
    return f'"{sys.executable}" "{script}"'


async def register(api, command, mode="batch", args="", *, probe=False):
    info = await api("agent-cli/inspect", {"command": command})
    assert info["available"] and info["argv"][-1].endswith("内部工具 codeagent.py")
    payload = {"command": command, "fingerprint": info["fingerprint"], "confirmed": True}
    if probe:
        await api("agent-cli/probe", {**payload, "confirmed": False}, denied=True)
        suggestion = await api("agent-cli/probe", payload)
        assert suggestion["mode"] == "batch" and "--prompt" in suggestion["args"]
    profile = (await api("agent-cli/save", {
        **payload, "name": "模拟内部助手", "mode": mode, "args": args, "output": "auto", "timeout": 30,
    }))["profile"]
    assert profile["available"] and not profile["verified"]
    return profile


async def create_run(api, profile, intent, goal="", refs=None):
    preview = await api("agent-runs/preview", {
        "profile_id": profile["id"], "mode": profile["mode"], "intent": intent,
        "goal": goal, "refs": refs or {},
    })
    owner = secrets.token_hex(16)
    start = {"preview_id": preview["preview_id"], "request_id": owner, "confirmed": True}
    await api("agent-runs", {**start, "confirmed": False}, denied=True)
    first = await api("agent-runs", start)
    # A lost HTTP reply cannot lead to a second process or a second model charge.
    assert (await api("agent-runs", start))["id"] == first["id"]
    assert (await api("agent-runs/lookup", {"request_id": owner}))["id"] == first["id"]
    await api("agent-runs", {**start, "request_id": secrets.token_hex(16)}, denied=True)
    path = "agent-runs/" + first["id"]
    assert "owner" not in await api(path)
    return path, owner


async def observe(api, path, marker=None):
    transcript = ""
    cursor = 0
    async with asyncio.timeout(30):
        while True:
            run = await api(f"{path}?after={cursor}")
            assert run["cursor"] >= cursor
            cursor = run["cursor"]
            transcript += run["output"]
            if marker is not None and marker in transcript:
                return run
            if run["state"] in {"succeeded", "cancelled", "failed"}:
                assert marker is None, run.get("error")
                return run
            await asyncio.sleep(.04)


async def complete(api, profile, intent, *args):
    path, owner = await create_run(api, profile, intent, *args)
    if profile["mode"] == "interactive":
        assert not (await observe(api, path, "CODEAGENT_READY"))["sent"]
        await api(path + "/send", {}, denied=True)
        await api(path + "/send", {"owner": owner})
        await api(path + "/send", {"owner": owner})  # a lost response must not cause replay
    result = await observe(api, path)
    assert result["state"] == "succeeded", result.get("error")
    assert not (await api(f"{path}?after={result['cursor']}"))["output"]
    return result["result"]


@pytest.mark.parametrize("mode,args", [
    ("batch", "--prompt {prompt}"), ("batch", ""), ("interactive", ""),
])
async def test_cli_from_inspection_to_real_agent_submit_and_library(api, command, mode, args):
    profile = await register(api, command, mode, args, probe=bool(args))
    key = profile["id"]
    await api("agent-cli/default", {"id": key})
    assert (await api("agent-cli"))["default_id"] == key
    challenge = await complete(api, profile, "test")
    assert challenge["kind"] == "analysis" and "回传" in challenge["text"]
    entry = next(row for row in (await api("agent-cli"))["profiles"] if row["id"] == key)
    assert entry["verified"] and entry["verified_modes"] == [mode]

    draft = await complete(api, profile, "create", "检查远程设备磁盘空间")
    assert draft["kind"] == "draft" and draft["definition"]["steps"][0]["action"] == "df -h"
    assert not (await api("workflows/list", {}))["workflows"]
    original = await api("workflows/save", {"definition": draft["definition"], "request_id": secrets.token_hex(16)})
    refs = {"id": original["id"], "revision": original["revision"]}
    edit = await complete(api, profile, "edit", "改名为核对设备信息", refs)
    assert edit["id"] == original["id"] and edit["revision"] == original["revision"]
    assert edit["definition"]["name"] == "核对设备信息"
    assert (await api("workflows/get", {"id": original["id"]}))["name"] == "查看磁盘空间"
    saved = await api("workflows/save", {**refs, "definition": edit["definition"], "request_id": secrets.token_hex(16)})
    assert saved["id"] == original["id"] and saved["revision"] == original["revision"] + 1
    assert (await api("workflows/get", {"id": saved["id"]}))["name"] == "核对设备信息"
    await api("agent-cli/remove", {"id": key})
    assert not (await api("agent-cli"))["default_id"]


async def test_terminal_input_resize_and_cancel_are_owner_only(api, command):
    profile = await register(api, command, "interactive")
    path, owner = await create_run(api, profile, "create", "查看磁盘空间")
    await observe(api, path, "CODEAGENT_READY")
    for action, body in (
        ("send", {}), ("input", {"request_id": secrets.token_hex(16), "data": "size\r"}),
        ("resize", {"cols": 88, "rows": 30}), ("cancel", {}),
        ("finish", {"text": "not a result"}),
    ):
        await api(path + "/" + action, {**body, "owner": secrets.token_hex(16)}, denied=True)
    await api(path + "/resize", {"owner": owner, "cols": 88, "rows": 30})
    payload = {"owner": owner, "request_id": secrets.token_hex(16), "data": "size\r"}
    await api(path + "/input", payload)
    await api(path + "/input", payload)
    await api(path + "/input", {**payload, "data": "different\r"}, denied=True)
    await observe(api, path, "SIZE=88x30")
    await api(path + "/cancel", {"owner": owner})
    run = await observe(api, path)
    assert run["state"] == "cancelled" and not run.get("result")
    assert (await api(path))["output"].count("SIZE=88x30") == 1
    await api(path + "/send", {"owner": owner}, denied=True)


async def test_manual_selection_is_not_proof_of_an_automatic_reply(api, command, tmp_path):
    # Login dialogs can emit earlier answers. The manager cannot accept one
    # until the intended prompt has been sent to this specific CLI process.
    (tmp_path / "内部工具 codeagent.py").write_text("""
import json, os, subprocess, time
argv = json.loads(os.environ["RMG_AGENT_SUBMIT_ARGV"])
argv.insert(-4, "--json")
early = b'{"kind":"needs_input","text":"old answer"}'
result = subprocess.run([*argv, "--file", "-"], input=early, capture_output=True)
assert result.returncode != 0 and json.loads(result.stdout)["error"]["code"] == "agent_task_closed"
print("PREMATURE_REJECTED", flush=True)
input()
print("WAIT_FOR_SELECTION", flush=True)
time.sleep(60)
""", encoding="utf-8")
    profile = await register(api, command, "interactive")
    path, owner = await create_run(api, profile, "create", "检查磁盘空间")
    await observe(api, path, "PREMATURE_REJECTED")
    selected = {"kind": "needs_input", "text": "请确认检查目录。"}
    body = {"owner": owner, "text": json.dumps(selected)}
    await api(path + "/finish", body, denied=True)
    await api(path + "/send", {"owner": owner})
    await observe(api, path, "WAIT_FOR_SELECTION")
    await api(path + "/finish", body)
    run = await observe(api, path)
    assert run["state"] == "succeeded" and run["manual"] and run["result"] == selected
    entry = next(row for row in (await api("agent-cli"))["profiles"] if row["id"] == profile["id"])
    assert not entry["verified"] and not entry["verified_modes"]


@pytest.mark.skipif(os.name != "posix", reason="Linux n_tty line discipline")
async def test_long_prompt_is_not_delivered_to_a_canonical_terminal(api, command, tmp_path):
    (tmp_path / "内部工具 codeagent.py").write_text(
        'print("READY", flush=True)\ninput()\nprint("RECEIVED")\n', encoding="utf-8")
    profile = await register(api, command, "interactive")
    path, owner = await create_run(api, profile, "create", "本机回环" * 400)
    await observe(api, path, "READY")
    error = await api(path + "/send", {"owner": owner}, denied=True)
    assert error["code"] == "agent_line_limit"
    await api(path + "/cancel", {"owner": owner})
    run = await api(path)
    assert not run["delivered"] and not run["result"]
    assert "RECEIVED" not in run["output"] and "本机回环" not in run["output"]


async def test_agent_trust_flow_requires_authorized_origin_and_current_binary(api, command, tmp_path):
    await api("agent-cli", denied=True, authorized=False)
    await api("agent-cli/inspect", {"command": command}, denied=True, origin=False)
    await api("agent-cli/inspect", {"command": command + " | codeagent"}, denied=True)
    info = await api("agent-cli/inspect", {"command": command})
    body = {"command": command, "fingerprint": info["fingerprint"], "name": "未知工具", "mode": "batch"}
    await api("agent-cli/save", body, denied=True)
    profile = await register(api, command)
    preview = await api("agent-runs/preview", {
        "profile_id": profile["id"], "mode": "batch", "intent": "test",
    })
    with (tmp_path / "内部工具 codeagent.py").open("a", encoding="utf-8") as changed:
        changed.write("\n# new version\n")
    await api("agent-runs", {"preview_id": preview["preview_id"], "request_id": secrets.token_hex(16),
                             "confirmed": True}, denied=True)
    await api("agent-cli/probe", {"command": command, "fingerprint": info["fingerprint"],
                                  "confirmed": True}, denied=True)
    await api("agent-runs/preview", {
        "profile_id": profile["id"], "mode": "batch", "intent": "create", "goal": "查看磁盘空间", "refs": {},
    }, denied=True)
    entry = next(row for row in (await api("agent-cli"))["profiles"] if row["id"] == profile["id"])
    assert entry["changed"] and not entry["available"]


async def test_one_binding_keeps_both_launch_modes_and_rechecks_their_scripts(api, tmp_path):
    source = Path(__file__).resolve().parents[1] / "scripts" / "fixtures" / "codeagent.py"
    paths = [tmp_path / name for name in ("单次运行.py", "交互终端.py")]
    for path in paths:
        shutil.copyfile(source, path)
    command = f'"{sys.executable}"'
    info = await api("agent-cli/inspect", {"command": command})
    batch = f'"{paths[0]}" --prompt {{prompt}}'
    interactive = f'"{paths[1]}"'
    payload = {
        "name": "双模式助手", "command": command, "fingerprint": info["fingerprint"], "confirmed": True,
        "mode": "batch", "args": batch, "batch_args": batch, "interactive_args": interactive,
    }
    await api("agent-cli/save", {**payload, "interactive_args": batch}, denied=True)
    profile = (await api("agent-cli/save", payload))["profile"]
    for mode in ("batch", "interactive"):
        await complete(api, {**profile, "mode": mode}, "test")
    entry = next(row for row in (await api("agent-cli"))["profiles"] if row["id"] == profile["id"])
    assert set(entry["verified_modes"]) == {"batch", "interactive"}
    preview = await api("agent-runs/preview", {
        "profile_id": profile["id"], "mode": "interactive", "intent": "test",
    })
    assert preview["argv"][1:] == [str(paths[1])]
    with paths[1].open("a", encoding="utf-8") as changed:
        changed.write("\n# changed after preview\n")
    await api("agent-runs", {"preview_id": preview["preview_id"], "request_id": secrets.token_hex(16),
                             "confirmed": True}, denied=True)
    stale = next(row for row in (await api("agent-cli"))["profiles"] if row["id"] == profile["id"])
    assert stale["changed"] and not stale["available"] and not stale["verified_modes"]


@pytest.mark.parametrize("mode", ["batch", "interactive"])
async def test_exit_zero_and_visible_answer_are_not_authoritative(api, command, tmp_path, mode):
    # No dynamic challenge in stdout, no 'rmg agent submit' in the terminal.
    # Merely seeing the example JSON on the screen must never verify a binding.
    (tmp_path / "内部工具 codeagent.py").write_text("""
import sys
if sys.stdin.isatty():
    print("READY", flush=True)
    input()
else:
    sys.stdin.read()
print('{"kind":"analysis","text":"RMG_OK_invalid"}')
""", encoding="utf-8")
    profile = await register(api, command, mode)
    path, owner = await create_run(api, profile, "test")
    if mode == "interactive":
        await observe(api, path, "READY")
        await api(path + "/send", {"owner": owner})
    run = await observe(api, path)
    assert run["state"] == "failed" and not run.get("result")
    assert "RMG_OK_invalid" in (await api(path))["output"]
    entry = next(row for row in (await api("agent-cli"))["profiles"] if row["id"] == profile["id"])
    assert not entry["verified"] and not entry["verified_modes"]


@pytest.mark.parametrize("mode", ["batch", "interactive"])
async def test_agent_submit_must_not_disclose_custom_environment(api, command, tmp_path, monkeypatch, mode):
    value = secrets.token_hex(18)  # a synthetic canary, never read a real credential
    monkeypatch.setenv("MOCK_AGENT_VALUE", value)
    (tmp_path / "内部工具 codeagent.py").write_text("""
import json, os, subprocess, sys, time
if sys.stdin.isatty():
    print("READY", flush=True)
    input()
else:
    sys.stdin.read()
canary = os.environ["MOCK_AGENT_VALUE"]
print(canary[:9], flush=True, end='')
time.sleep(.05)
print(canary[9:], flush=True)
argv = json.loads(os.environ["RMG_AGENT_SUBMIT_ARGV"])
body = json.dumps({"kind":"needs_input","text": "Explain " + canary}).encode()
ack = subprocess.run([*argv, "--file", "-"], input=body, capture_output=True)
sys.exit(ack.returncode)
""", encoding="utf-8")
    info = await api("agent-cli/inspect", {"command": command})
    profile = (await api("agent-cli/save", {
        "name": "私有程序", "command": command, "mode": mode, "fingerprint": info["fingerprint"],
        "confirmed": True, "env_names": ["MOCK_AGENT_VALUE"],
    }))["profile"]
    path, owner = await create_run(api, profile, "create", "查看磁盘空间")
    if mode == "interactive":
        await observe(api, path, "READY")
        await api(path + "/send", {"owner": owner})
    await observe(api, path)
    run = await api(path)
    assert value not in json.dumps(run)
    assert run["state"] == "failed" and not run.get("result")
    assert "[REDACTED]" in run["output"]
    assert value not in json.dumps(await api("agent-runs"))


@pytest.mark.parametrize("mode", ["batch", "interactive"])
async def test_internal_agent_discovered_by_single_path_name(api, tmp_path, monkeypatch, mode):
    source = Path(__file__).resolve().parents[1] / "scripts" / "fixtures" / "codeagent.py"
    if os.name == "nt":
        node = shutil.which("node.exe")
        if not node:
            pytest.skip("npm-style launcher requires Node on Windows")
        binary = Path(node)
        # Exercise an npm shim without executing cmd.exe. The resolved Node
        # entry point inherits the actual ConPTY/pipes and the one-use channel.
        (tmp_path / "codeagent.cmd").write_text(
            '@node "%dp0%\\node_modules\\codeagent\\cli.js" %*\n', encoding="utf-8")
        entry = tmp_path / "node_modules" / "codeagent" / "cli.js"
        entry.parent.mkdir(parents=True)
        entry.write_text(
            "const [python,fixture]=" + json.dumps([sys.executable, str(source)]) + ";\n"
            "const run=require('node:child_process').spawnSync(python,"
            "[fixture,...process.argv.slice(2)],{stdio:'inherit'});process.exit(run.status??1);",
            encoding="utf-8")
    else:
        binary = tmp_path / "codeagent"
        binary.write_bytes(b"#!/usr/bin/env python3\n" + source.read_bytes())
        binary.chmod(0o700)
    monkeypatch.setenv("PATH", os.pathsep.join((str(tmp_path), os.environ["PATH"])))
    info = await api("agent-cli/inspect", {"command": "codeagent"})
    assert info["available"] and Path(info["path"]) == binary.resolve()
    assert info["suggested_name"] == "codeagent"
    profile = (await api("agent-cli/save", {
        "name": "命令行助手", "command": "codeagent", "mode": mode,
        "fingerprint": info["fingerprint"], "confirmed": True,
    }))["profile"]
    draft = await complete(api, profile, "create", "查看磁盘空间")
    assert draft["definition"]["steps"][0]["action"] == "df -h"

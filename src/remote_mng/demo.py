"""Isolated, offline example with real SSH, SFTP and managed test receipts."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
from urllib.parse import urlsplit
import webbrowser

from . import agent_actions
from .client import Client
from .config import atomic_json
from .daemon import run as serve
from .demo_devices import devices
from .errors import RemoteError
from .session_identity import cli_source
from .testing_simulator import CTPSimulator


def definition(stale=False):
    steps = []
    def step(key, label, role, action=None, kind="remote", **fields):
        steps.append({"id": key, "label": label, "role": role, "kind": kind,
                      "needs": [steps[-1]["id"]] if steps else [], "when": "success",
                      **({"action": action} if action else {}), **fields})

    step("build", "生成演示包", "buildhost", "build-demo", produces="/out/board.pkg")
    step("version", "记录包版本", "buildhost", "read-build-id", capture_version=True)
    step("send", "传输并核对文件", "loader", kind="transfer", from_role="buildhost",
         source="{{steps.build.output}}", destination_dir="/in", overwrite=True)
    step("load", "加载设备版本", "loader", ("load-stale" if stale else "load-demo") + " /in/board.pkg")
    step("verify", "回读运行版本", "loader", "read-running-id", verify_version_from="version")
    step("test", "运行回环测试", "tester", kind="test", test="sim-prbs",
         parameters={"duration": .15, "outcome": "pass"})
    return {"format": "remote-mng.workflow", "version": 2, "name": "回环演示 · 构建与板端验证",
            "description": "仅供本机模拟器。演示包只写入独立目录，命令不适用于真实设备。",
            "requires": [], "steps": steps,
            "roles": [{"kind": "device", "key": key, "label": label} for key, label in
                      (("buildhost", "编译机"), ("loader", "加载节点"), ("tester", "测试节点"))]}


async def example(client):
    """Seed a reference run, demonstrate stale firmware, then leave the fixed flow ready for review."""
    call = client.call
    async def save(version, *, stale=False, previous=None):
        update = {k: previous[k] for k in ("id", "revision")} if previous else {}
        return await call("workflow.save", {**update, "definition": definition(stale),
                                             "request_id": f"demo-definition-{version}"})

    async def execute(flow, request):
        ref = {k: flow[k] for k in ("id", "revision")}
        preview = await call("workflow.preflight", ref)
        return await agent_actions.workflow_run(call, {**ref, "request_id": request,
                                                       "review_token": preview["review_token"]}, 40)

    initial = await save(1)
    binding = await call("workflow.bind", {"id": initial["id"], "revision": initial["revision"],
                         "bindings": {"buildhost": "demo-build", "loader": "demo-loader", "tester": "sim-ssh"}})
    baseline = await execute(binding, "demo-first")
    if baseline["state"] != "succeeded" or baseline["test_verdict"] != "pass":
        raise RemoteError("demo_failed", "演示基准未完成，请查看原运行。", {"run_id": baseline["id"]})
    stale = await save(2, stale=True, previous=binding)
    blocked = await execute(stale, "demo-stale")
    steps = {step["id"]: step for step in blocked["timeline"]}
    if (blocked["baseline"] != baseline["id"] or steps["verify"].get("version_matched") is not False
            or steps["test"]["state"] != "skipped" or steps["test"].get("test_run_id")):
        raise RemoteError("demo_failed", "演示未能确认版本拦截。", {"run_id": blocked["id"]})
    corrected = await save(3, previous=stale)
    return {"workflow_id": corrected["id"], "revision": corrected["revision"],
            "baseline": baseline["id"], "baseline_verdict": baseline["test_verdict"],
            "run_id": blocked["id"], "expected_version": steps["verify"]["expected_version"],
            "version_id": steps["verify"]["version_id"], "test_state": steps["test"]["state"]}


async def run(directory=None, *, once=False, no_open=False, as_json=False):
    if directory:
        root = Path(directory).expanduser().absolute()
        try:
            root.mkdir(mode=0o700, parents=True)
        except FileExistsError as exc:
            raise RemoteError("simulator_directory_exists", "请用新的演示目录，已有数据不会被覆盖。") from exc
    else:
        root = Path(tempfile.mkdtemp(prefix="rmg-demo-"))
    home = root / "home"
    home.mkdir(mode=0o700)
    simulator = CTPSimulator(root / "testing")
    async with devices(root / "devices") as targets:
        try:
            await simulator.start()
            config = simulator.document()
            config["targets"].update(targets)
            atomic_json(home / "config.json", config)
            client = Client(home=home, autostart=False)
            client.caller = cli_source("demo", "回环演示")
            server = asyncio.create_task(serve(home))
            try:
                async with asyncio.timeout(30):
                    while not client.info():
                        if server.done():
                            await server
                            raise RemoteError("demo_failed", "演示管理器已停止。")
                        await asyncio.sleep(.04)
                result = {"simulator": True, "home": str(home), **await example(client)}
                if once:
                    return result
                if not no_open and not as_json:
                    url = urlsplit((await client.call("server.ui"))["url"])
                    link = url._replace(query="view=operations&run=" + result["run_id"]).geturl()
                    try:
                        result["browser_requested"] = bool(await asyncio.to_thread(webbrowser.open, link))
                    except Exception:
                        result["browser_requested"] = False
                if as_json:
                    print(json.dumps(result, ensure_ascii=False), flush=True)
                else:
                    print("回环演示已就绪。首次测试通过，第二次回读到旧版，已拦截测试。")
                    print("点「查看验证与差异」对比两次记录。打开工作流，核对并运行已修正的版本。")
                    print(f'重新打开演示   rmg --home "{home}" ui --workflow-run {result["run_id"]}')
                    print("按 Ctrl+C 停止演示。记录保留在独立目录。", flush=True)
                await server
            finally:
                if not server.done():
                    server.cancel()
                await asyncio.gather(server, return_exceptions=True)
        finally:
            await simulator.close()

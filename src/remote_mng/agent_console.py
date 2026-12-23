"""Local dashboard only. No Agent launching through Web IDE, RPC or imported tasks."""
from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
import re
import tempfile
import time

from . import agent_process
from .agent_diagnostics import start_failure
from .agent_profiles import Profiles, confirmed_options, inspect_command, require
from .agent_runs import ACTIVE, Run, _exit_error, identifier, prepare
from .console_http import console_result, read_console_object
from .errors import RemoteError

_PROFILE_PARAMS = {
    "inspect": {"command"},
    "probe": {"command", "confirmed", "fingerprint", "cwd", "env_names", "use_shell"},
    "save": {"id", "command", "confirmed", "fingerprint", "name", "mode", "args", "batch_args", "interactive_args", "output", "timeout", "env_names",
             "cwd", "use_shell", "set_default"},
    "default": {"id"}, "remove": {"id"},
}
_RUN_PARAMS = {"cancel": set(), "resize": {"cols", "rows"}, "send": set(),
               "finish": {"text"}, "input": {"data", "request_id"}}


async def probe(params, registry):
    info = confirmed_options(params)
    chunks = []
    size = 0

    def collect(channel, data):
        nonlocal size
        size += len(data)
        require(size <= 131072, "命令帮助过长，请手动配置。")
        chunks.append(data)

    try:
        with tempfile.TemporaryDirectory(prefix="rmg-help-") as cwd:
            async with asyncio.timeout(8):
                work = Path(info["cwd"] or cwd)
                launch = await registry.launch(info, Path(cwd))
                proc = await agent_process.spawn(launch.with_args(["--help"]), cwd=work,
                                                  env=launch.env, interactive=False, on_output=collect)
                try:
                    code = await proc.wait()
                finally:
                    with contextlib.suppress(Exception):
                        await proc.close()
        require(code == 0, _exit_error(code, "".join(chunks)))
    except TimeoutError:
        raise RemoteError("agent_probe_failed", "读取帮助超时。可先保存并测试启动。") from None
    except OSError as exc:
        raise RemoteError("agent_probe_failed", start_failure(exc).summary()) from None
    except ValueError:
        raise RemoteError("agent_probe_failed", "读取帮助失败，请核对路径，或手动配置。") from None
    help_text = "".join(chunks)
    args = ""
    hints = []
    if re.search(r"(?<!\S)--prompt(?:[= ,]|$)", help_text):
        args = "--prompt {prompt}"
    elif re.search(r"(?<!\S)--print\b", help_text):
        args = "--print"
    elif re.search(r"(?mi)^\s+exec\s+", help_text):
        args = "exec {prompt}"
    batch = bool(args or re.search(r"(?i)\bstdin\b|standard input|标准输入", help_text))
    hints.append("根据命令帮助建议单次调用，请测试结果回传。" if batch else "未识别单次调用参数，请核对或试用交互终端。")
    if re.search(r"(?i)--resume\b", help_text):
        hints.append("程序支持恢复会话，本次只启动新会话。")
    return dict(mode="batch" if batch else "interactive", args=args, output="auto", hints=hints)


def install_agent_console(app, manager):
    previews, runs = {}, {}
    probing = False

    def profiles():
        nonlocal registry
        if registry is None:
            registry = Profiles(manager.config.home)
        return registry

    registry = None

    async def config(request):
        nonlocal probing
        if request.method in ("GET", "HEAD"):
            return console_result(profiles().list())
        action = request.match_info["action"]
        params = await read_console_object(request, _PROFILE_PARAMS[action], limit=16384)
        if action == "inspect":
            return console_result(inspect_command(params.get("command")))
        if action == "probe":
            require(not probing, "正在读取另一个程序的帮助。")
            probing = True
            try:
                return console_result(await probe(params, profiles()))
            finally:
                probing = False
        binding = None
        if action == "save" and params.get("use_shell"):
            info = confirmed_options(params)
            binding = (await profiles().launch(info)).binding
        return console_result(profiles().change(action, params, binding=binding))

    async def preview(request):
        params = await read_console_object(request, {"profile_id", "mode", "goal", "refs", "intent"}, limit=65536)
        plan = await prepare(manager, profiles(), params)
        for key in list(previews):
            if previews[key]["expires"] <= time.monotonic():
                del previews[key]
        while len(previews) >= 24:
            previews.pop(next(iter(previews)))
        previews[plan["public"]["preview_id"]] = plan
        return console_result(plan["public"])

    async def index(request):
        if request.method in ("GET", "HEAD"):
            return console_result({"runs": [run.view(compact=True) for run in reversed(runs.values())]})
        lookup = request.path.endswith("/lookup")
        params = await read_console_object(request, {"request_id"} if lookup else {
            "request_id", "preview_id", "confirmed"})
        ticket = identifier(params.get("request_id"))
        for run in runs.values():
            if run.owner == ticket:
                require(lookup or run.preview["public"]["preview_id"] == params.get("preview_id"),
                        "请求编号已关联另一项任务。")
                return console_result(run.view())
        if lookup:
            raise RemoteError("not_found", "未找到这次调用，请检查原窗口和管理器。")
        plan = previews.get(identifier(params.get("preview_id")))
        require(params.get("confirmed") is True and plan and plan["expires"] > time.monotonic(),
                "本次预览已过期或已经使用，请重新核对。")
        current = profiles().resolve(plan["profile"]["id"])
        require(current["available"] and current["signature"] == plan["profile"]["signature"],
                "程序或配置已更新，请重新核对后发送。")
        require(sum(r.state in ACTIVE for r in runs.values()) < 3, "已有三项调用，请先完成其中一项。")
        while len(runs) >= 24:
            runs.pop(next(key for key, item in runs.items() if item.state not in ACTIVE))
        del previews[params["preview_id"]]
        run = Run(plan, ticket, profiles())
        runs[run.id] = run
        run.job = getattr(manager, "launch", asyncio.create_task)(run.run())
        return console_result(run.view())

    async def detail(request):
        run = runs.get(request.match_info["id"])
        if not run:
            raise RemoteError("not_found", "未找到任务。管理器重启后不会重新发送任务。")
        if request.method in ("GET", "HEAD"):
            cursor = request.query.get("after", "0")
            require(re.fullmatch(r"[0-9]{1,9}", cursor))
            return console_result(run.view(int(cursor)))
        action = request.match_info["action"]
        params = await read_console_object(request, {"owner"} | _RUN_PARAMS[action])
        try:
            await run.act(action, params)
        except agent_process.TerminalLineTooLong:
            raise RemoteError("agent_line_limit", "内容超过本机终端单行限制，本次未写入。请缩小范围或改用直接调用。") from None
        except (OSError, ValueError):
            raise RemoteError("agent_input_unknown", "输入状态不明，请查看原终端，不要重复发送。") from None
        return console_result({"accepted": True})

    async def cleanup(_):
        await asyncio.gather(*(run.stop() for run in runs.values()))
        runs.clear()
        previews.clear()

    app.on_shutdown.append(cleanup)
    root = "/ui/api/"
    app.router.add_get(root + "agent-cli", config)
    app.router.add_post(root + "agent-cli/{action:inspect|probe|save|default|remove}", config)
    app.router.add_post(root + "agent-runs/preview", preview)
    app.router.add_post(root + "agent-runs/lookup", index)
    app.router.add_get(root + "agent-runs", index)
    app.router.add_post(root + "agent-runs", index)
    app.router.add_get(root + "agent-runs/{id}", detail)
    app.router.add_post(root + "agent-runs/{id}/{action:cancel|resize|send|input|finish}", detail)

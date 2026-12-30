"""One local Agent registry and run lifecycle shared by the desktop UI and authenticated clients."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import secrets
from pathlib import Path
import re
import tempfile
import time

from . import agent_process
from .agent_diagnostics import start_failure
from .agent_profiles import Profiles, confirmed_options, inspect_command, require
from .agent_runs import ACTIVE, Run, _exit_error, identifier, prepare
from .errors import RemoteError
from .session_identity import request_actor

PROFILE_PARAMS = {
    "inspect": {"command"},
    "probe": {"command", "confirmed", "fingerprint", "cwd", "env_names", "use_shell"},
    "save": {"id", "command", "confirmed", "fingerprint", "name", "mode", "args", "batch_args", "interactive_args", "output", "timeout", "env_names",
             "cwd", "use_shell", "set_default"},
    "default": {"id"}, "remove": {"id"},
}
RUN_PARAMS = {"cancel": set(), "resize": {"cols", "rows"}, "send": set(),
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
                                                  env={**launch.env, "RMG_AGENT_CHILD": "1"}, interactive=False, on_output=collect)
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


PREVIEW_PARAMS = {"profile_id", "mode", "goal", "refs", "intent"}


class AgentRuntime:
    def __init__(self, manager):
        self.manager = manager
        self.previews = {}
        self.runs = {}
        self.probing = False
        self.registry = None
        self.key = secrets.token_bytes(32)

    @property
    def profiles(self):
        if self.registry is None:
            self.registry = Profiles(self.manager.config.home)
        return self.registry

    @staticmethod
    def origin(native):
        if not native:
            return "console"
        actor = request_actor()
        return json.dumps(["local", actor["kind"], actor.get("id")])

    def ticket(self, value, native):
        if not native:
            return identifier(value)
        # Request IDs serve as owner capabilities. Namespace them by caller
        # and manager lifetime so they cannot control another window's terminal.
        message = self.origin(True) + "/" + identifier(value)
        return hmac.digest(self.key, message.encode(), hashlib.sha256).hex()

    async def config(self, action, params):
        if action == "list":
            require(not params)
            return self.profiles.list()
        require(action in PROFILE_PARAMS and params.keys() <= PROFILE_PARAMS[action])
        if action == "inspect":
            return inspect_command(params.get("command"))
        if action == "probe":
            require(not self.probing, "正在读取另一个程序的帮助。")
            self.probing = True
            try:
                return await probe(params, self.profiles)
            finally:
                self.probing = False
        binding = None
        if action == "save" and params.get("use_shell"):
            info = confirmed_options(params)
            binding = (await self.profiles.launch(info)).binding
        return self.profiles.change(action, params, binding=binding)

    async def preview(self, params, *, native=False):
        require(params.keys() <= PREVIEW_PARAMS)
        if "profile_id" not in params:
            suggested = self.profiles.list()["suggested_id"]
            require(suggested, "请选择本次使用的本机 Agent，可用 agent profile list 查看。")
            params = {**params, "profile_id": suggested}
        plan = await prepare(self.manager, self.profiles, params)
        plan["origin"] = self.origin(native)
        for key in list(self.previews):
            if self.previews[key]["expires"] <= time.monotonic():
                del self.previews[key]
        while len(self.previews) >= 24:
            self.previews.pop(next(iter(self.previews)))
        self.previews[plan["public"]["preview_id"]] = plan
        return plan["public"]

    def listing(self, *, native=False):
        return {"runs": [run.status() if native else run.view(compact=True) for run in reversed(self.runs.values())]}

    def start(self, params, *, lookup=False, native=False):
        fields = {"request_id"} if lookup else {"request_id", "preview_id", "confirmed"}
        require(params.keys() <= fields)
        ticket = self.ticket(params.get("request_id"), native)
        for run in self.runs.values():
            if run.preview["origin"] == self.origin(native) and secrets.compare_digest(run.owner, ticket):
                require(lookup or run.preview["public"]["preview_id"] == params.get("preview_id"),
                        "请求编号已关联另一项任务。")
                return run.view()
        if lookup:
            raise RemoteError("not_found", "未找到这次调用，请检查原窗口和管理器。")
        plan = self.previews.get(identifier(params.get("preview_id")))
        require(params.get("confirmed") is True and plan and plan["origin"] == self.origin(native)
                and plan["expires"] > time.monotonic(),
                "本次预览已过期或已经使用，请重新核对。")
        current = self.profiles.resolve(plan["profile"]["id"])
        require(current["available"] and current["signature"] == plan["profile"]["signature"],
                "程序或配置已更新，请重新核对后发送。")
        require(sum(r.state in ACTIVE for r in self.runs.values()) < 3, "已有三项调用，请先完成其中一项。")
        while len(self.runs) >= 24:
            self.runs.pop(next(key for key, item in self.runs.items() if item.state not in ACTIVE))
        del self.previews[params["preview_id"]]
        run = Run(plan, ticket, self.profiles)
        self.runs[run.id] = run
        run.job = getattr(self.manager, "launch", asyncio.create_task)(run.run())
        return run.view()

    def get(self, run_id):
        run = self.runs.get(identifier(run_id))
        if not run:
            raise RemoteError("not_found", "未找到任务。管理器重启后不会重新发送任务。")
        return run

    async def act(self, run_id, action, params, *, native=False):
        require(action in RUN_PARAMS and params.keys() <= {"owner"} | RUN_PARAMS[action])
        run = self.get(run_id)
        require(run.preview["origin"] == self.origin(native), "请用原调用入口操作。")
        params = {**params, "owner": self.ticket(params.get("owner"), native)}
        try:
            await run.act(action, params)
        except agent_process.TerminalLineTooLong:
            raise RemoteError("agent_line_limit", "内容超过本机终端单行限制，本次未写入。请缩小范围或改用直接调用。") from None
        except (OSError, ValueError):
            raise RemoteError("agent_input_unknown", "输入状态不明，请查看原终端，不要重复发送。") from None
        return {"accepted": True}

    async def close(self):
        await asyncio.gather(*(run.stop() for run in self.runs.values()))
        self.runs.clear()
        self.previews.clear()

    async def call(self, method, params):
        """Accept only named local operations. No caller can supply an executable via a run."""
        group, action = method.rsplit(".", 1)
        params = dict(params)
        if group == "agent.profile":
            if action in {"remove", "default"}:
                require(params.pop("confirmed", False) is True, "请先确认变更的配置。")
            if action in {"probe", "save"}:
                if "use_shell" not in params:
                    params["use_shell"] = inspect_command(params.get("command"))["shell_candidate"]
                if action == "save":
                    mode = params.get("mode", "interactive")
                    require(isinstance(mode, str))
                    params.setdefault("args", params.get(mode + "_args", ""))
            return await self.config(action, params)
        if group != "agent.run":
            raise RemoteError("unknown_method", "Unknown Agent operation")
        if action == "preview":
            if params.get("intent") == "launch":
                params.setdefault("mode", "interactive")
            preview = await self.preview(params, native=True)
            return {**preview, "request_id": secrets.token_hex(16)}
        if action in {"start", "lookup"}:
            return self.start(params, lookup=action == "lookup", native=True)
        if action == "list":
            require(not params)
            return self.listing(native=True)
        run_id = params.pop("id", None)
        if action == "get":
            after = params.pop("after", 0)
            owner = params.pop("owner", None)
            require(not params and type(after) is int and after >= 0)
            run = self.get(run_id)
            # A caller name/ID is display metadata. Even matching it never grants
            # access to another invocation's prompt, terminal or diagnostic data.
            if owner is None:
                require(not after, "请用原请求编号作为 owner 读取后续输出。")
                return run.status()
            require(run.preview["origin"] == self.origin(True)
                    and secrets.compare_digest(run.owner, self.ticket(owner, True)),
                    "请从原调用入口使用本次请求编号读取输出。")
            return run.view(after)
        if action in RUN_PARAMS:
            if action in {"input", "finish"}:
                require(params.pop("confirmed", False) is True, "请先核对终端和本次输入，勿替用户授权。")
            return await self.act(run_id, action, params, native=True)
        raise RemoteError("unknown_method", "Unknown Agent operation")


def agent_runtime(manager):
    service = getattr(manager, "agent_runtime", None)
    if service is None:
        service = manager.agent_runtime = AgentRuntime(manager)
    return service

"""One bounded CLI run per confirmed preview, independent from remote input ownership."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
from pathlib import Path
import re
import secrets
import tempfile
import time
import uuid

from . import agent_intents, agent_process, agent_reply
from .agent_diagnostics import Failure, exit_failure, start_failure
from .agent_environment import is_sensitive
from .agent_profiles import mode_arguments, require
from .errors import RemoteError
from .redact import Redactor

MAX_BYTES = 1024 * 1024
ACTIVE = ("starting", "running")


def identifier(value):
    require(isinstance(value, str) and re.fullmatch("[A-Za-z0-9_-]{16,96}", value), "缺少有效的本次请求编号。")
    return value


def _credential_values(env):
    return [value for name, value in env.items() if len(value) > 3 and is_sensitive(name)]


def _exit_error(code, text):
    return exit_failure(code, text).summary()


def _test_request():
    expected = "RMG_OK_" + secrets.token_hex(8)
    return dict(intent="test", expected=expected, context="",
                prompt='只回复这个 JSON 对象，不调用工具，不读取文件。{"kind":"analysis","text":"' + expected + '"}')


async def prepare(manager, profiles, params):
    profile = profiles.resolve(params.get("profile_id"))
    require(profile["available"], "未找到可用的程序或路径已变化，请在设置中重新核对。")
    mode = params.get("mode", profile["mode"])
    args = mode_arguments(profile, mode)
    intent, goal, refs = params.get("intent"), params.get("goal", ""), params.get("refs", {})
    if intent == "launch":
        require(mode == "interactive", "测试启动需要交互终端。")
        goal, refs = "测试启动", {}
        prepared = dict(intent=intent, prompt="", context="")
    elif intent == "test":
        goal, refs = "测试 Agent 连接", {}
        prepared = _test_request()
    else:
        prepared = await agent_intents.prepare(manager, intent, goal, refs)
    prompt = prepared["prompt"]
    if mode == "interactive" and intent != "launch":
        # A single input must never contain terminal controls or a second command.
        prompt = re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", prompt)
        if not profile["builtin"]:
            prompt += (" 若支持本地回传，可将结果 JSON 用环境变量 RMG_AGENT_SUBMIT_ARGV 指定的参数数组加 "
                       "--file - 从标准输入提交一次。无需运行其他程序。")
    preview_id = secrets.token_hex(16)
    session = None
    if mode == "interactive" and intent != "launch" and profile["id"] == "claude":
        session = str(uuid.uuid4())
        args += ["--session-id", session]
    public = dict(preview_id=preview_id, prompt=prompt, context=prepared["context"], path=profile["path"],
                  argv=[*profile["argv"], *args], environment=profile["environment"], mode=mode, name=profile["name"],
                  command=profile["command"], launcher=profile["launcher"], signature=profile["signature"],
                  env_names=profile["env_names"], cwd=profile["cwd"], use_shell=profile["use_shell"])
    return dict(public=public, prepared=prepared, profile=profile, refs=refs, goal=goal,
                session=session, args=tuple(args), expires=time.monotonic() + 300)


class Run:
    def __init__(self, preview, owner, profiles):
        self.id = secrets.token_hex(16)
        self.owner = owner
        self.preview = preview
        self.profile = preview["profile"]
        self.profiles = profiles
        self.intent = preview["prepared"]["intent"]
        self.mode = preview["public"]["mode"]
        self.interactive = self.mode == "interactive"
        self.started = time.time()
        self.state = "starting"
        self.sent = False
        self.delivered = False
        self.manual = False
        self.reply_dir = None
        self.error = ""
        self.result = None
        self.output = ""
        self.discarded_cursor = 0
        self.diagnostic = ""
        self.size = 0
        self.proc = None
        self.input_ids = {}
        self.finished = asyncio.Event()
        self.write_lock = asyncio.Lock()
        self.job = None
        self.diagnosis = None
        self.stage = "启动程序"
        self.env = {}
        self.redactors = {}

    def _configure_io(self, env):
        self.env = env
        values = _credential_values(env) + [env[n] for n in self.profile["env_names"] if len(env.get(n, "")) >= 4]
        self.redactors = {channel: Redactor(values) for channel in ("stdout", "stderr")}

    def _diagnose(self, failure, code=None):
        p = self.profile
        self.diagnosis = dict(stage=self.stage, code=code, entry=p["launcher"], target=p["target"],
                              username=p["username"], environment=p["environment"], cwd=p["cwd"] or "独立临时目录",
                              shell=p["shell"] if p["use_shell"] else "", detail=failure.message,
                              hint=failure.hint, evidence=failure.evidence)
        return RemoteError("agent_exit", failure.message)

    def _exit(self, code):
        # PTY diagnostics are mixed into stdout. For pipes, prefer stderr to
        # avoid interpreting echoed user input or the model response as errors.
        self.diagnostic += self.redactors["stderr"].feed("", final=True)
        failure = exit_failure(code, self.diagnostic or self.output,
                               terminal=self.interactive, entry=self.profile["launcher"])
        if code in (126, 127):
            # Never replay untrusted startup output in the failure/history
            # response. A live reader may already have advanced its cursor.
            self.discarded_cursor = len(self.output)
            self.output = ""
        return self._diagnose(failure, code)

    def status(self):
        """Only fixed metadata for native readers without a private owner ticket."""
        return dict(id=self.id, mode=self.mode, intent=self.intent, state=self.state, sent=self.sent,
                    started_at=self.started, manual=self.manual, delivered=self.delivered, status_only=True)

    def view(self, after=0, *, compact=False):
        cursor = self.discarded_cursor or len(self.output)
        require(0 <= after <= cursor, "无效的输出位置，请重新打开记录。")
        info = dict(id=self.id, profile_id=self.profile["id"], name=self.profile["name"], mode=self.mode,
                    intent=self.intent, goal=self.preview["goal"], state=self.state, sent=self.sent,
                    error=self.error, started_at=self.started, manual=self.manual, delivered=self.delivered)
        if compact:
            return info
        return dict(info, output=self.output[after:] if self.interactive or not self.profile["builtin"] else "",
                    cursor=cursor if self.interactive or not self.profile["builtin"] else 0,
                    refs=self.preview["refs"], result=self.result, diagnosis=self.diagnosis)

    def receive(self, channel, text):
        self.size += len(text.encode())
        if self.size > MAX_BYTES:
            raise RemoteError("agent_output_limit", "输出超过 1 MiB，已停止调用。请缩小范围。")
        # Only PTY display data or the answer, never stderr diagnostics or credentials.
        if channel == "stdout":
            self.output += self.redactors[channel].feed(text)
        else:
            self.diagnostic = (self.diagnostic + self.redactors[channel].feed(text))[-8192:]

    def _accept(self, value):
        require(self.redactors["stdout"].structured(value) == value and "[REDACTED]" not in str(value),
                "返回内容含受保护的环境变量值，请检查程序输出。")
        if self.intent == "test":
            require(value == {"kind": "analysis", "text": self.preview["prepared"]["expected"]},
                    "程序已启动，但没有按要求返回测试结果。请核对登录、参数与输出方式。")
            return {"kind": "analysis", "text": "已完成真实请求和结果回传。"}
        return agent_intents.validate_result(self.preview["prepared"], value)

    def _parse(self, text):
        return self._accept(agent_reply.batch_value(text, self.intent, "auto" if self.interactive else self.profile["output"], self.profile["id"]))

    async def _interact(self, work):
        # Only the per-run return file or a typed final response can complete the
        # task automatically. PTY text (including echoed prompts) is never evidence.
        waiting = asyncio.create_task(self.proc.wait())
        try:
            while True:
                await asyncio.wait([waiting], timeout=0.2)
                if waiting.done():
                    code = waiting.result()  # Never supersede an output/transport failure with a late file.
                    if code:
                        raise self._exit(code)
                if self.finished.is_set():
                    return self.result
                if self.delivered:
                    value = agent_reply.submitted(self.reply_dir)
                    if value is not None:
                        return self._accept(value)
                    if session := self.preview["session"]:
                        response = await asyncio.to_thread(
                            agent_reply.claude_message,
                            self.env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude", work, session,
                            self.preview["public"]["prompt"])
                        if response:
                            return self._parse(response)
                if waiting.done():
                    code = waiting.result()
                    if self.intent == "launch":
                        raise self._diagnose(Failure("终端已退出，未能确认就绪。请检查交互参数或改用直接调用。"), code)
                    raise self._diagnose(Failure("程序已退出，没有收到可验证的回答。请核对登录状态或回传方式。"), code)
        finally:
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)

    async def _execute(self, folder):
        if self.profile["cwd"]:
            work = Path(self.profile["cwd"])
        else:
            work = folder / "workspace"
            work.mkdir(mode=0o700)
        self.stage = "加载终端配置" if self.profile["use_shell"] else "启动程序"
        launch = await self.profiles.launch(self.profile, folder)
        self._configure_io(launch.env)
        self.stage = "启动程序"
        self.reply_dir = folder / "return"
        if not self.interactive:
            self.reply_dir.mkdir(mode=0o700)
        env = {**self.env, "RMG_AGENT_CHILD": "1"}
        if not self.profile["builtin"] and self.intent != "launch":
            env.update(agent_reply.channel_env(self.reply_dir, self.id))
        prompt = self.preview["public"]["prompt"]
        argv = launch.with_args(self.preview["args"])
        stdin = None
        if not self.interactive:
            if "{prompt}" in argv:
                argv[argv.index("{prompt}")] = prompt
            else:
                stdin = prompt + "\n"
        self.proc = await agent_process.spawn(argv, cwd=work, env=env, interactive=self.interactive,
                                              on_output=self.receive, stdin=stdin)
        self.state = "running"
        self.sent = self.delivered = not self.interactive
        try:
            if self.interactive:
                return await self._interact(work)
            code = await self.proc.wait()
            self.output += self.redactors["stdout"].feed("", final=True)
            if code != 0:
                raise self._exit(code)
            self.stage = "验证回传"
            submitted = agent_reply.submitted(self.reply_dir)
            if submitted is not None:
                return self._accept(submitted)
            return self._parse(self.output)
        finally:
            with contextlib.suppress(Exception):
                await self.proc.close()

    async def run(self):
        try:
            with tempfile.TemporaryDirectory(prefix="rmg-agent-") as folder:
                async with asyncio.timeout(self.profile["timeout"]):
                    result = await self._execute(Path(folder).resolve())
            self.result = result
            self.state = "succeeded"
            if self.intent == "launch":
                self.profiles.launched.add(self.profile["signature"])
            elif not self.manual:
                self.profiles.verified.add((self.profile["signature"], self.mode))
        except asyncio.CancelledError:
            self.state = "cancelled"
            self.error = ("已结束测试终端。" if self.intent == "launch"
                          else "已停止本机 Agent。已发送的模型请求可能仍会计费。")
        except RemoteError as exc:
            self.state, self.error = "failed", exc.message
        except TimeoutError:
            self.state, self.error = "failed", "本次调用超时，已停止程序。请核对结果后再决定是否重试。"
        except OSError as exc:
            self.state = "failed"
            if self.proc is None:
                self.error = self._diagnose(start_failure(exc)).message
            else:
                self.error = "无法访问本机程序或工作目录，请核对路径和权限。"
        except Exception:
            self.state, self.error = "failed", "本机程序未能完成任务，请检查程序路径、启动权限和调用方式。"
        finally:
            if self.state != "succeeded":
                self.result = None
                if self.state == "failed":
                    if not self.diagnosis and self.stage != "验证回传":
                        self._diagnose(Failure(self.error))
                    if self.intent == "launch":
                        self.profiles.launched.discard(self.profile["signature"])
                    self.profiles.verified.discard((self.profile["signature"], self.mode))
            self.diagnostic = ""
            if self.state == "failed" and self.profile["builtin"] and not self.interactive:
                self.output = ""
            self.env.clear()
            self.redactors.clear()
            self.proc = None
            self.preview["prepared"] = {}
            self.preview["public"].pop("prompt", None)
            self.preview["public"].pop("context", None)

    async def stop(self):
        if self.state in ACTIVE:
            if not self.job.cancelling():
                self.job.cancel()
            await asyncio.shield(asyncio.gather(self.job, return_exceptions=True))
            if self.state in ACTIVE:  # Cancelled before the first coroutine step.
                self.state = "cancelled"

    async def act(self, action, params):
        owner = identifier(params.get("owner"))
        require(secrets.compare_digest(self.owner, owner), "请回到发起这次调用的窗口操作。")
        if action == "cancel":
            await self.stop()
            return
        require(self.interactive)
        async with self.write_lock:
            if action == "send" and self.sent:
                require(self.delivered, "未能确认输入状态，请检查原终端，切勿重发。")
                return
            require(self.state == "running" and self.proc and not self.finished.is_set(), "本次终端尚未就绪或已经关闭。")
            if action == "send":
                require(self.intent != "launch", "测试启动不会发送需求。")
                require(not self.reply_dir.exists(), "回传目录已被提前使用，请停止本次调用。")
                self.reply_dir.mkdir(mode=0o700)
                self.sent = True  # Unconfirmed delivery must never be replayed.
                prompt = self.preview["public"]["prompt"]
                if self.profile["builtin"]:
                    await self.proc.write("\x1b[200~" + prompt + "\x1b[201~")
                    await asyncio.sleep(0.25)
                    require(self.state == "running" and self.proc, "本次终端已关闭。")
                    await self.proc.write("\r")
                else:
                    await self.proc.write(prompt + "\r")
                self.delivered = True
                self.stage = "验证回传"
            elif action == "input":
                key = identifier(params.get("request_id"))
                text = params.get("data")
                require(isinstance(text, str) and 0 < len(text.encode()) <= 16384)
                digest = hashlib.sha256(text.encode()).hexdigest()
                if key in self.input_ids:
                    previous, delivered = self.input_ids[key]
                    require(previous == digest, "同一输入编号不能用于不同内容。")
                    if not delivered:
                        raise RemoteError("agent_input_unknown", "未能确认上次输入状态，请查看原终端，不要重发。")
                    return
                require(len(self.input_ids) < 10000, "已达到本次终端输入上限。")
                self.input_ids[key] = (digest, False)
                await self.proc.write(text)
                self.input_ids[key] = (digest, True)
            elif action == "resize":
                cols, rows = params.get("cols"), params.get("rows")
                require(type(cols) is int and type(rows) is int and 1 <= cols <= 1000 and 1 <= rows <= 600)
                await self.proc.resize(cols, rows)
            elif action == "finish":
                if self.intent == "launch":
                    require(self.output.strip() and "text" not in params, "请等待终端显示启动界面再确认。")
                    self.result = {"kind": "analysis", "text": "已确认终端可以启动。"}
                    self.manual = True
                    self.finished.set()
                    return
                text = params.get("text")
                require(self.delivered and isinstance(text, str) and 0 < len(text) <= 65536)
                require(self.intent != "test", "测试必须由程序自行回传。")
                self.result = self._parse(text)
                self.manual = True
                self.finished.set()

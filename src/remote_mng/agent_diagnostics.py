"""Translate short, recognisable process diagnostics without exposing CLI output."""
from __future__ import annotations

import errno
import re
from typing import NamedTuple


class Failure(NamedTuple):
    message: str
    hint: str = ""
    evidence: str = ""

    def summary(self):
        return self.message + self.hint


_ACCESS = "请核对启动入口、脚本解释器和工作目录的执行权限。"
_MISSING = "请核对启动入口、脚本首行的解释器路径和工作目录。"
_FORMAT = "请核对程序的系统架构和启动脚本首行。"


def start_failure(exc):
    # A failed spawn has no child exit status. Never expose exc.filename or argv.
    if exc.errno in (errno.EACCES, errno.EPERM):
        return Failure("系统拒绝执行该程序。", _ACCESS, errno.errorcode[exc.errno])
    if exc.errno == errno.ENOEXEC:
        return Failure("系统不能执行该文件。", _FORMAT, "ENOEXEC")
    if exc.errno == errno.ENOENT:
        return Failure("找不到启动所需的程序或目录。", _MISSING, "ENOENT")
    return Failure("无法启动本机程序，请核对程序路径和工作目录。")


# Use a closed vocabulary. Even the path after "exec:" can contain a token,
# user input, or a whole command line. Only a shell line number may vary.
_REASONS = (
    ("bad interpreter", r"bad interpreter|错误的解释器|解释器错误"),
    ("Exec format error", r"exec format|cannot execute binary|可执行文件格式错误"),
    ("Not a directory", r"not a directory|不是目录|不是一个目录"),
    ("Is a directory", r"is a directory|是一个目录|是目录"),
    ("Permission denied", r"permission denied|权限不够|没有权限|权限被拒绝|拒绝访问"),
    ("Operation not permitted", r"operation not permitted|不允许的操作"),
    ("No such file or directory", r"no such file or directory|没有那个文件或目录|没有该文件或目录"),
    ("command not found", r"command not found|not found|找不到命令|未找到命令"),
)
_LINE = re.compile(r"^.{1,512}?[:：]\s*(?:line\s+|第\s*)([1-9][0-9]{0,5})\s*(?:行)?[:：]", re.I)


def _execution_failure(code, text, *, terminal, entry):
    # PTY output multiplexes stdout/stderr. Only attribute setsid's report to
    # our outer launcher when it names this exact entry in the terminal path.
    last_reason = ""
    for line in reversed(text[-8192:].splitlines()):
        line = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
        reason = next((label for label, pattern in _REASONS if re.search(pattern, line, re.I)), "")
        if not reason:
            continue
        if reason == "bad interpreter":
            return Failure(f"启动脚本的解释器无法执行（{code}）。",
                           "请核对脚本首行的解释器路径、换行格式和执行权限。", reason)
        if reason == "Exec format error":
            return Failure(f"程序格式不兼容（{code}）。", _FORMAT, reason)
        if terminal and entry and line.startswith(f"setsid: failed to execute {entry}:"):
            return Failure(f"终端无法执行启动入口（{code}）。", _ACCESS if code == 126 else _MISSING,
                           "setsid · " + reason)
        if line.startswith(("/usr/bin/env:", "/bin/env:")):
            return Failure(f"env 无法执行指定的程序（{code}）。",
                           "请核对脚本所需的解释器或命令是否在 PATH 中且可执行。", reason)
        location = _LINE.match(line)
        if location or re.match(r"^(?:/bin/)?(?:ba|da|z)?sh: \d+: ", line):
            source = f"脚本第 {location[1]} 行" if location else "脚本"
            hint = ("请核对该行调用的程序路径及执行权限。" if code == 126 else
                    "请核对该行依赖的命令、PATH 和运行环境。")
            if reason == "Is a directory":
                hint = "命令指向了目录，请核对脚本拼接的程序路径。"
            elif reason == "Not a directory":
                hint = "程序路径中的目录无效，请核对脚本拼接的路径。"
            return Failure(f"{source}无法执行依赖命令（{code}）。", hint, reason)
        last_reason = last_reason or reason
    if last_reason:
        return Failure(f"程序退出（{code}），未能确定执行失败的位置。",
                       _ACCESS if code == 126 else _MISSING, last_reason)
    return Failure(f"程序退出（{code}），未提供可识别的执行错误。",
                   "请核对启动入口及其依赖的运行环境。")


def exit_failure(code, text, *, terminal=False, entry=""):
    if code in (126, 127):
        return _execution_failure(code, text, terminal=terminal, entry=entry)
    if re.search(r"not a tty|requires? (?:a )?(?:tty|terminal)|not (?:a )?terminal|inappropriate ioctl", text, re.I):
        return Failure("程序需要终端。请切换到交互终端后测试启动。")
    if re.search(r"subscription|insufficient.balance|billing|quota|payment.required|额度|余额|订阅", text, re.I):
        return Failure("模型服务拒绝请求，请核对该账号的订阅、余额或调用额度。")
    if re.search(r"not logged in|login required|authenticate|unauthori[sz]ed|invalid.api.key|/login|未登录", text, re.I):
        return Failure("本机 Agent 需要登录。请在管理器所在环境完成登录后再试。")
    if re.search(r"unknown (?:option|argument)|unrecognized arguments|unexpected argument|invalid option", text, re.I):
        return Failure("程序不支持当前调用参数，请核对本机 CLI 版本或编辑启动方式。")
    return Failure(f"程序返回退出码 {code}。请核对登录状态、参数和本机权限。")

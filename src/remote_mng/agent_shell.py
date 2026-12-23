"""Bounded lookup in a user-authorized interactive shell, separate from Agent I/O."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import re

from . import agent_process
from .errors import RemoteError

# No shell is started while typing, listing profiles, or previewing a request.
# Do not interpret project files, arguments, model input or terminal output as code.
_NAME = re.compile(r"[a-zA-Z_][a-zA-Z_0-9.+-]{0,127}")
# A disposable terminal lets normal -t guards work. Noncanonical reads return
# immediately, so startup prompts can never consume task text or need user input.
_TTY = r'''
if [[ -t 0 && -x /usr/bin/stty ]]; then
    /usr/bin/stty -echo -icanon min 0 time 0 -opost
fi
'''
_BASH = r'''
set +o history
set +m
HISTFILE=/dev/null
if [[ -r "$HOME/.bashrc" ]]; then
    builtin source "$HOME/.bashrc"
fi
set +o history
set +m
HISTFILE=/dev/null
'''
_ZSH = r'''
unsetopt MONITOR
HISTFILE=/dev/null
for _rmg_rc in .zshenv .zshrc; do
    if [[ -r "$HOME/$_rmg_rc" ]]; then
        builtin source "$HOME/$_rmg_rc"
    fi
done
unsetopt MONITOR
HISTFILE=/dev/null
'''
_LOOKUP = r'''
# Print a NUL-framed record only after initialization. No parsing of "export"
# listings, splitting on newlines or evaluation of shell-escaped values.
if [[ -t 0 ]]; then /usr/bin/stty -opost || exit 1; fi
builtin printf '\0rmg\0'
if [[ -n "$BASH_VERSION" ]]; then
    if [[ -n "${BASH_ALIASES[$1]-}" ]]; then
        builtin printf 'alias\0%s\0' "${BASH_ALIASES[$1]}"
    elif builtin declare -F -- "$1" >/dev/null; then
        builtin printf 'function\0%s\0' "$(builtin declare -f -- "$1")"
    else
        builtin printf 'file\0\0'
    fi
else
    if (( $+aliases[$1] )); then
        builtin printf 'alias\0%s\0' "$aliases[$1]"
    elif (( $+functions[$1] )); then
        builtin printf 'function\0%s\0' "$functions[$1]"
    else
        builtin printf 'file\0\0'
    fi
fi
# Explicitly selected names may be shell-local (legacy profiles).
shift
if (( $# )); then builtin export "$@"; fi
exec /usr/bin/env -0
'''


def shell_for(command):
    if os.name != "posix" or not _NAME.fullmatch(command):
        return ""
    import pwd
    try:
        shell = os.environ.get("SHELL") or pwd.getpwuid(os.getuid()).pw_shell
        if shell in ("/bin/bash", "/usr/bin/bash", "/bin/zsh", "/usr/bin/zsh") and os.access(shell, os.X_OK):
            return shell
    except (KeyError, OSError):
        pass
    return ""


def _lookup_argv(shell):
    # No command arguments, prompts, variable values or callback reach startup scripts.
    if shell.endswith("/bash"):
        return [shell, "--noprofile", "--norc", "-ic", _TTY + _BASH + _LOOKUP, "bash"]
    return [shell, "-fic", _TTY + _ZSH + _LOOKUP, "zsh"]


def function_argv(shell, folder, name, definition):
    # Use the exact function checked at dispatch. Never source rc files again in the
    # presence of a PTY, the prompt, the reply channel, or a different working directory.
    # The private script is removed with the run. Keep its contents off the command line.
    path = folder / "agent-function"
    if shell.endswith("/bash"):
        flags = ["--noprofile", "--norc"]
    else:
        flags = ["-f"]
        definition = "function " + name + " {\n" + definition + "\n}"
    with path.open("x", encoding="utf-8") as output:
        output.write(definition + '\n"$@"\n')
    return [shell, *flags, str(path), name]


async def lookup(shell, name, env, names):
    """Read the command and exported environment together. Nothing is logged or stored."""
    argv = [*_lookup_argv(shell), name, *names]
    tty = os.access("/usr/bin/stty", os.X_OK) and os.access("/usr/bin/setsid", os.X_OK)
    chunks = []
    size = 0

    def collect(channel, text):
        nonlocal size
        size += len(text)
        if size > 262144:
            raise RemoteError("agent_shell", "终端配置输出过长。请检查 Shell 配置或关闭按终端启动。")
        if channel == "stdout":
            chunks.append(text)

    try:
        async with asyncio.timeout(6):
            proc = await agent_process.spawn(argv, cwd=Path.home(), env=env, interactive=tty, on_output=collect)
            try:
                status = await proc.wait()
            finally:
                await proc.close()
    except TimeoutError:
        raise RemoteError("agent_shell", "加载终端配置超时。请检查 Shell 启动脚本或关闭按终端启动。") from None
    except OSError:
        raise RemoteError("agent_shell", "无法打开本机 Shell。请检查路径与权限或关闭按终端启动。") from None
    fields = "".join(chunks).partition("\0rmg\0")[2].split("\0")
    if status or len(fields) < 3 or fields[0] not in ("file", "function", "alias") or fields[-1]:
        raise RemoteError("agent_shell", "无法读取终端配置。请检查 Shell 启动脚本或关闭按终端启动。")
    exports = {}
    for item in fields[2:-1]:
        key, sep, value = item.partition("=")
        if sep and key:
            exports[key] = value
    return fields[0], fields[1], exports

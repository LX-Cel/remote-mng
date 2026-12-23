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
_BASH = r'''
set +o history
set +m
HISTFILE=/dev/null
if [[ -r "$HOME/.bashrc" ]]; then
    builtin source "$HOME/.bashrc" </dev/null >/dev/null 2>&1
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
        builtin source "$HOME/$_rmg_rc" </dev/null >/dev/null 2>&1
    fi
done
unsetopt MONITOR
HISTFILE=/dev/null
'''
_LOOKUP = r'''
builtin printf '\0rmg\0'
if [[ -n "$BASH_VERSION" ]]; then
    if [[ -n "${BASH_ALIASES[$1]-}" ]]; then
        builtin printf 'alias\0%s\0' "${BASH_ALIASES[$1]}"
    elif builtin declare -F -- "$1" >/dev/null; then
        builtin printf 'function\0%s\0' "$(builtin declare -f -- "$1")"
    else
        builtin printf 'file\0\0'
    fi
    shift
    for _rmg_key in "$@"; do builtin printf '%s\0' "${!_rmg_key-}"; done
else
    if (( $+aliases[$1] )); then
        builtin printf 'alias\0%s\0' "$aliases[$1]"
    elif (( $+functions[$1] )); then
        builtin printf 'function\0%s\0' "$functions[$1]"
    else
        builtin printf 'file\0\0'
    fi
    shift
    for _rmg_key in "$@"; do builtin printf '%s\0' "${(P)_rmg_key}"; done
fi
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
    # Suppress startup chatter and prevent the rc file consuming a request on stdin.
    if shell.endswith("/bash"):
        return [shell, "--noprofile", "--norc", "-ic", _BASH + _LOOKUP, "bash"]
    return [shell, "-fic", _ZSH + _LOOKUP, "zsh"]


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
    """Resolve only the approved name and allowlisted variables. Discard all other output."""
    keys = sorted(names)
    argv = [*_lookup_argv(shell), name, *keys]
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
            proc = await agent_process.spawn(argv, cwd=Path.home(), env=env, interactive=False, on_output=collect)
            try:
                status = await proc.wait()
            finally:
                await proc.close()
    except TimeoutError:
        raise RemoteError("agent_shell", "加载终端配置超时。请检查 Shell 启动脚本或关闭按终端启动。") from None
    except OSError:
        raise RemoteError("agent_shell", "无法打开本机 Shell。请检查路径与权限或关闭按终端启动。") from None
    fields = "".join(chunks).partition("\0rmg\0")[2].split("\0")
    if status or len(fields) != len(keys) + 3 or fields[0] not in ("file", "function", "alias"):
        raise RemoteError("agent_shell", "无法读取终端配置。请检查 Shell 启动脚本或关闭按终端启动。")
    for key, value in zip(keys, fields[2:-1], strict=True):
        if value:
            env[key] = value
        else:
            env.pop(key, None)
    return fields[:2]

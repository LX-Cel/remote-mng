"""Classify launch failures without turning error messages into a log channel."""
from __future__ import annotations

import errno
import json
import os
import secrets
import sys

import pytest

from remote_mng.agent_diagnostics import exit_failure, start_failure
from remote_mng.agent_profiles import Profiles, inspect_command
from remote_mng.agent_runs import Run, prepare


@pytest.mark.parametrize(("code", "text", "message", "reason"), [
    (126, "setsid: failed to execute /bin/agent: Permission denied", "终端", "setsid · Permission denied"),
    (127, "setsid: failed to execute /bin/agent: No such file or directory",
     "终端", "setsid · No such file or directory"),
    (126, "/bin/agent: line 7: exec: /private/worker: cannot execute: Permission denied",
     "脚本第 7 行", "Permission denied"),
    (126, "/bin/agent: 第 12 行：/private/worker: 权限不够", "脚本第 12 行", "Permission denied"),
    (126, "/bin/agent: line 2: /private/worker: Is a directory", "脚本第 2 行", "Is a directory"),
    (126, "/bin/agent: line 2: /private/worker: Not a directory", "脚本第 2 行", "Not a directory"),
    (127, "/bin/agent: line 4: internal-private: command not found", "脚本第 4 行", "command not found"),
    (126, "bash: /private/worker: /private/python: bad interpreter: Permission denied",
     "解释器", "bad interpreter"),
    (127, "/usr/bin/env: ‘private’: No such file or directory", "env", "No such file or directory"),
    (126, "/private/worker: cannot execute binary file: Exec format error", "格式", "Exec format error"),
    (126, "private-account: Permission denied", "未能确定", "Permission denied"),
    (126, "private: command line omitted", "未提供", ""),
])
def test_exit_reports_only_recognized_evidence(code, text, message, reason):
    failure = exit_failure(code, "\x1b[31m" + text + "\x1b[0m\r\n", terminal=True, entry="/bin/agent")
    assert message in failure.message and str(code) in failure.message
    assert failure.evidence == reason and failure.hint
    assert "private" not in str(failure) and "\x1b" not in str(failure)
    assert "只填" not in str(failure)


@pytest.mark.parametrize(("terminal", "entry"), [(False, "/bin/agent"), (True, "/another")])
def test_nested_setsid_is_not_misreported_as_the_outer_launch(terminal, entry):
    failure = exit_failure(126, "setsid: failed to execute /bin/agent: Permission denied",
                           terminal=terminal, entry=entry)
    assert "未能确定" in failure.message and "setsid" not in failure.evidence


def test_spawn_errno_has_no_invented_exit_code_or_path():
    failure = start_failure(PermissionError(errno.EACCES, "message", "/private/agent"))
    assert failure.evidence == "EACCES" and "执行权限" in failure.hint
    assert "126" not in str(failure) and "private" not in str(failure)


async def _run(command, mode, state):
    registry = Profiles(state)
    profile = registry.change("save", dict(command=command, confirmed=True, mode=mode,
                                           fingerprint=inspect_command(command)["fingerprint"]))["profile"]
    plan = await prepare(None, registry, dict(profile_id=profile["id"], mode=mode,
                                              intent="launch" if mode == "interactive" else "test"))
    run = Run(plan, secrets.token_hex(16), registry)
    await run.run()
    return run


@pytest.mark.skipif(os.name != "posix", reason="Bash diagnostics")
@pytest.mark.parametrize("mode", ["interactive", "batch"])
@pytest.mark.parametrize("code", [126, 127])
async def test_real_wrapper_reports_the_failing_line(mode, code, tmp_path):
    # A directory cannot be exec'd even on WSL mounts that ignore chmod.
    if code == 126:
        (tmp_path / "private-helper").mkdir()
    entry = tmp_path / "codeagent"
    entry.write_text('#!/bin/bash\nexec "${0%/*}/private-helper" "$@"\n', encoding="utf8")
    entry.chmod(0o700)
    run = await _run(f'"{entry}"', mode, tmp_path / "rmg")
    result = run.view()
    assert result["diagnosis"]["entry"] == str(entry)
    assert result["diagnosis"]["code"] == code
    assert "脚本第 2 行" in result["error"]
    assert "private-helper" not in json.dumps(result)
    assert result["diagnosis"]["evidence"] == ("Is a directory" if code == 126 else "No such file or directory")


@pytest.mark.parametrize("mode", ["interactive", "batch"])
async def test_agent_failure_tail_and_history_do_not_expose_startup_output(mode, tmp_path):
    program = tmp_path / "internal.py"
    program.write_text(
        "import sys\n"
        "print('synthetic-startup-secret', flush=True)\n"
        "if not sys.stdout.isatty(): print('x' * 16000, file=sys.stderr)\n"
        "print('agent: line 9: /private/worker: Permission denied', file=sys.stderr)\n"
        "sys.exit(126)\n", encoding="utf8")
    run = await _run(f'"{sys.executable}" "{program}"', mode, tmp_path / "rmg")
    result = run.view()
    assert result["state"] == "failed" and result["diagnosis"]["code"] == 126
    assert "第 9 行" in result["error"] and result["diagnosis"]["evidence"] == "Permission denied"
    assert not result["output"] and not run.diagnostic
    assert result["cursor"] > 1
    for view in [result, run.view(after=1), run.view(compact=True)]:
        payload = json.dumps(view)
        assert "private/worker" not in payload and "synthetic-startup-secret" not in payload

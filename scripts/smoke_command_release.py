"""Validate installed bare CLI commands in isolated Windows/POSIX profiles.

Windows PATH persistence is unit-tested against a fake registry. This smoke
injects only the private command directory into child shells; it never mutates
the real user's registry, profile, installation, Skill, or default manager.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import time

from smoke_manager import foreground_mode, start_manager

from remote_mng.runtime import subprocess_environment, wait_process_exit


def smoke(build_result):
    build = json.loads(build_result.read_text(encoding="utf-8"))
    candidate = build_result.parent / "onedir/rmg" / ("rmg.exe" if os.name == "nt" else "rmg")
    checks = []
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="rmg command 中文's ") as temporary:
        base = Path(temporary).resolve()
        profile, root, home, claude = (base / name for name in ("profile", "program", "state's 中文", "claude"))
        profile.mkdir()
        env = subprocess_environment(independent=True)
        env.update(HOME=str(profile), USERPROFILE=str(profile), LOCALAPPDATA=str(profile / "Local"),
                   APPDATA=str(profile / "Roaming"), XDG_CONFIG_HOME=str(profile / ".config"),
                   CLAUDE_CONFIG_DIR=str(claude))
        env.pop("RMG_HOME", None)
        env.pop("ZDOTDIR", None)
        env["PATH"] = str(Path(os.environ["SystemRoot"]) / "System32") if os.name == "nt" else "/usr/bin:/bin"

        def run(argv, *, environment=None):
            result = subprocess.run(argv, env=environment or env, cwd=base, capture_output=True,
                                    text=True, encoding="utf-8", timeout=150)
            if result.returncode:
                raise AssertionError(f"CLI smoke failed ({result.returncode}): {result.stderr[:500]}")
            return json.loads(result.stdout)

        arguments = [str(candidate), "--json", "--home", str(home), "bootstrap", build["artifact"],
                     "--sha256", build["sha256"], "--repository", "LX-Cel/remote-mng", "--tag", "v" + build["version"],
                     "--preview", "--offline", "--no-start", "--install-dir", str(root), "--claude-dir", str(claude)]
        installed = run(arguments)
        integration = installed["command_integration"]
        assert integration["state"] == ("isolated" if os.name == "nt" else "ready"), integration
        checks.append("isolated_install_and_command_integration")
        private = dict(env)
        if os.name == "nt":
            private["PATH"] = str(root / "commands") + os.pathsep + env["PATH"]
            powershell = str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe")

            def shell(command):
                prefix = "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); "
                return run([powershell, "-NoProfile", "-Command", prefix + command], environment=private)

            def quote(text):
                return "'" + text.replace("'", "''") + "'"
            cmd = run([os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", "rmg --json doctor"], environment=private)
            assert Path(cmd["home"]).resolve() == home, (cmd["home"], str(home))
            checks.append("cmd_bare_rmg_bound_home")
        else:
            def shell(command):
                return run(["/bin/sh", "-c", '. "$HOME/.profile"; ' + command], environment=private)

            quote = shlex.quote
        for alias in ("rmg", "remote-mng"):
            doctor = shell(alias + " --json doctor")
            assert Path(doctor["home"]).resolve() == home, (doctor["home"], str(home))
            assert doctor["version"] == build["version"]
        checks.append("bare_commands_and_unicode_bound_home")
        alternate = base / "override's 中文"
        doctor = shell("rmg --json --home " + quote(str(alternate)) + " doctor")
        assert Path(doctor["home"]).resolve() == alternate, (doctor["home"], str(alternate))
        checks.append("explicit_home_override")
        manager_pid = None
        try:
            if foreground_mode():
                asyncio.run(start_manager(root / "versions" / build["version"] / candidate.name, home, base, env))
            ui = shell("rmg --json ui --no-open")
            assert ui["url"].startswith("http://127.0.0.1:"), "Expected a loopback console URL"
            manager_pid = shell("rmg --json server status").get("pid")
            launcher = ([powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", root / "bin/open-console.ps1"]
                        if os.name == "nt" else [root / "bin/open-console.sh"])
            direct = run([*launcher, "--json", "--no-open"], environment=private)
            assert direct["manager_status"] == "ready" and direct["browser_status"] == "not_requested"
            assert direct["url"] == ui["url"], "Both installed launchers must reach the same local console"
            checks.append("installed_console_launcher_reports_ready_and_returns_the_same_address")
            checks.append("bare_rmg_ui_connects_foreground_console" if foreground_mode() else "bare_rmg_ui_starts_local_console")
        finally:
            shell("rmg --json server stop")
            if manager_pid:
                assert asyncio.run(wait_process_exit(manager_pid, 15)), "The isolated manager did not finish exiting"
        repeated = run(arguments)
        assert repeated["action"] == "unchanged" and repeated["command_integration"]["state"] == integration["state"]
        checks.append("repeat_install_keeps_commands_available")
    return {"state": "passed", "version": build["version"], "platform": build["platform"],
            "artifact_sha256": build["sha256"],
            "seconds": round(time.monotonic() - start, 2), "checks": checks,
            "real_user_environment_changed": False,
            "windows_path_persistence": "fake-registry unit coverage; isolated child PATH in frozen smoke" if os.name == "nt" else None}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-result", type=Path, required=True)
    args = parser.parse_args()
    result = smoke(args.build_result.resolve())
    (args.build_result.parent / "command-release-smoke-result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result))

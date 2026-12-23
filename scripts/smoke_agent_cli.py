"""Browser acceptance with a private loopback manager and explicit model opt-in."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time

from aiohttp import web

from remote_mng import __version__
from remote_mng.core import Manager
from remote_mng.dashboard import install_dashboard


def mock_command(work, root):
    """Expose the offline mock as a plain codeagent command, including a Windows npm shim."""
    fixture = root / "scripts" / "fixtures" / "codeagent.py"
    bin_dir = work / "bin"
    bin_dir.mkdir()
    if os.name == "nt":
        (bin_dir / "codeagent.cmd").write_text(
            '@node "%dp0%\\node_modules\\codeagent\\cli.js" %*\n', encoding="utf-8")
        entry = bin_dir / "node_modules" / "codeagent" / "cli.js"
        entry.parent.mkdir(parents=True)
        entry.write_text(
            "const [python,fixture]=" + json.dumps([sys.executable, str(fixture)]) + ";\n"
            "const run=require('node:child_process').spawnSync(python,"
            "[fixture,...process.argv.slice(2)],{stdio:'inherit'});process.exit(run.status??1);",
            encoding="utf-8")
        denied = work / "denied.py"
        denied.write_text("raise SystemExit(126)\n", encoding="utf-8")
        failing_command = f'"{sys.executable}" "{denied}"'
    else:
        # The real installation path is not the terminal entry. Invoking the
        # dereferenced wrapper tries to exec a directory and genuinely exits 126.
        os.environ.update(HOME=str(work), ZDOTDIR=str(work), SHELL="/bin/bash")
        (work / ".bashrc").write_text('export CODEAGENT_HOME="$HOME/codeagentcli"\n', encoding="utf8")
        install = work / "codeagentcli"
        install.mkdir()
        (install / "app").mkdir()
        wrapper = install / "codeagent"
        wrapper.write_text('#!/bin/bash\n'
                           'if [[ "$0" == "$HOME/bin/codeagent" && "$CODEAGENT_HOME" != "$HOME/codeagentcli" ]]; '
                           'then exit 1; fi\nexec "${0%/*}/app" "$@"\n', encoding="utf8")
        wrapper.chmod(0o700)
        (bin_dir / "codeagent").symlink_to(wrapper)
        app = bin_dir / "app"
        app.write_bytes(b"#!/usr/bin/env python3\n" + fixture.read_bytes())
        app.chmod(0o700)
        failing_command = f'"{wrapper}"'
    os.environ["PATH"] = os.pathsep.join((str(bin_dir), os.environ["PATH"]))
    return failing_command


async def run(args):
    root = Path(__file__).resolve().parents[1]
    state = root / ".test-state" / "agent-browser"
    state.mkdir(mode=0o700, exist_ok=True, parents=True)
    evidence = state / secrets.token_hex(8)
    evidence.mkdir(mode=0o700)
    print("Browser evidence:", evidence, flush=True)
    if args.claude:
        config = os.environ.get("CLAUDE_CONFIG_DIR")
        if not config or Path(config).resolve() == (Path.home() / ".claude").resolve():
            raise SystemExit("Select an isolated CLAUDE_CONFIG_DIR for real Claude acceptance.")
    node_env = {k: v for k, v in os.environ.items()
                if not k.upper().startswith(("ANTHROPIC_", "CLAUDE_", "OPENAI_", "DEEPSEEK_"))}
    with tempfile.TemporaryDirectory(prefix="rmg-ui-") as temp:
        work = Path(temp)
        home = work / "home"
        if not args.claude:
            os.environ["CLAUDE_CONFIG_DIR"] = str(work / "claude")
            failing_command = mock_command(work, root)
        os.environ["RMG_HOME"] = str(home)
        manager = Manager(home)
        token = secrets.token_hex(32)
        started = time.time()
        app = web.Application()
        install_dashboard(app, manager, token, lambda: {
            "running": True, "version": __version__, "started_at": started, "pid": os.getpid()})
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            options = dict(port=runner.addresses[0][1], token=token, real=args.claude, mode=args.mode,
                           evidence=evidence.relative_to(root).as_posix(), checksOnly=args.checks_only,
                           denied="" if args.claude else failing_command)
            node = await asyncio.create_subprocess_exec(
                args.node, "scripts/smoke_agent_cli.cjs", cwd=root, stdin=asyncio.subprocess.PIPE, env=node_env)
            try:
                async with asyncio.timeout(360):
                    await node.communicate(json.dumps(options).encode())
                if node.returncode:
                    raise SystemExit(node.returncode)
            finally:
                if node.returncode is None:
                    node.kill()
                    await node.wait()
        finally:
            await runner.cleanup()
            await manager.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--node", default="node")
    parser.add_argument("--claude", action="store_true", help="Use the actual Claude CLI, which may incur charges")
    parser.add_argument("--checks-only", action="store_true",
                        help="Verify startup and round trips without creating or updating workflows")
    parser.add_argument("--mode", choices=["batch", "interactive", "both"], default="both")
    asyncio.run(run(parser.parse_args()))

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
    with tempfile.TemporaryDirectory(prefix="rmg-ui-") as temp:
        work = Path(temp)
        home = work / "home"
        if not args.claude:
            os.environ["CLAUDE_CONFIG_DIR"] = str(work / "claude")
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
                           evidence=evidence.relative_to(root).as_posix(),
                           command=f'"{sys.executable}" "{root / "scripts" / "fixtures" / "codeagent.py"}"')
            node_env = {k: v for k, v in os.environ.items()
                        if not k.upper().startswith(("ANTHROPIC_", "CLAUDE_", "OPENAI_", "DEEPSEEK_"))}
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
    parser.add_argument("--mode", choices=["batch", "interactive", "both"], default="both")
    asyncio.run(run(parser.parse_args()))

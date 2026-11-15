"""Own a loopback foreground manager when testing inside a restricted Windows job."""
import asyncio
import os
import subprocess
from pathlib import Path

from remote_mng.client import Client


def foreground_mode():
    return os.name == "nt" and os.environ.get("RMG_SMOKE_FOREGROUND") == "1"


def verify_hosted_restriction(blockers):
    if foreground_mode():
        assert len(blockers) == 1, blockers
        blocker = blockers[0]
        assert blocker.get("code") == "independent_process_unavailable" and blocker.get("winerror") == 5, blocker
        assert blocker.get("process_context", {}).get("in_job") is True and blocker.get("spawned") is False, blocker


async def start_manager(binary: Path, home: Path, base: Path, env):
    client = Client(home, autostart=False)
    if await client.healthy(client.info()):
        raise AssertionError("A manager already owns the smoke fixture")
    process = subprocess.Popen(
        [str(binary), "--home", str(home), "server", "run"], cwd=base, env=env,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    try:
        deadline = asyncio.get_running_loop().time() + 30
        while asyncio.get_running_loop().time() < deadline:
            if process.poll() is not None:
                raise AssertionError(f"Foreground smoke manager exited with {process.returncode}")
            if await client.healthy(client.info()):
                return process
            await asyncio.sleep(0.1)
        raise TimeoutError("Foreground smoke manager did not become ready")
    except BaseException:
        if process.poll() is None:
            process.terminate()
        await asyncio.to_thread(process.wait, 15)
        raise

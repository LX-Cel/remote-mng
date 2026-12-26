"""Run the development VSIX on a disposable Windows Code profile and an echo-only lab."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess
import uuid

import lab
from remote_mng.client import Client
from verify_vsix import verify

HERE = Path(__file__).resolve().parents[1]
BASE = HERE.parents[1] / ".test-state" / "vscode"


def code_binaries(install_dir: Path | None) -> tuple[Path, Path]:
    if os.name != "nt":
        raise SystemExit("Use lab.py on the workspace side for WSL and Remote SSH.")
    if install_dir is None:
        cli = shutil.which("code.cmd")
        if not cli:
            raise SystemExit("Specify the desktop VS Code installation with --code-root.")
        install_dir = Path(cli).parent.parent
    root = install_dir.resolve(strict=True)
    code, cli = root / "Code.exe", root / "bin" / "code.cmd"
    if not code.is_file() or not cli.is_file() or root.is_relative_to(HERE.parents[1]):
        raise SystemExit("Expected the installed desktop Code.exe and bin/code.cmd outside this checkout.")
    # code.cmd is a batch file. Refuse any shell metacharacter in paths handed to it.
    if any(c in str(root) + str(BASE) for c in '%!&^|<>"\r\n'):
        raise SystemExit("Use a checkout and VS Code directory without cmd metacharacters.")
    return code, cli


async def desktop(root: Path, code: Path, cli: Path, automated: bool):
    project = root / "工程 A"
    profile, extensions = root / "profile", root / "extensions"
    settings = profile / "User" / "settings.json"
    settings.parent.mkdir(parents=True)
    extensions.mkdir()
    options = {
        "remoteMng.installRoot": str(root / "install"), "remoteMng.stateHome": str(root / "state"),
        "window.dialogStyle": "custom", "workbench.startupEditor": "none",
        "workbench.editor.enablePreview": False, "workbench.secondarySideBar.defaultVisibility": "hidden",
        "window.restoreWindows": "none", "workbench.tips.enabled": False, "files.simpleDialog.enable": True,
        "workbench.enableExperiments": False, "telemetry.telemetryLevel": "off", "update.mode": "none",
        "extensions.autoUpdate": "off", "extensions.autoCheckUpdates": False, "chat.disableAIFeatures": True
    }
    settings.write_text(json.dumps(options, ensure_ascii=False, indent=2), encoding="utf-8")
    shutil.copyfile(root / "ready.json", root / "lab.json")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("VSCODE_", "ELECTRON_"))}
    isolated = [f"--user-data-dir={profile}", f"--extensions-dir={extensions}", "--disable-telemetry"]
    process = await asyncio.create_subprocess_exec(
        str(cli), *isolated, "--install-extension", str(BASE / "remote-mng-dev.vsix"),
        cwd=root, env=env, creationflags=subprocess.CREATE_NO_WINDOW)
    if await process.wait():
        raise RuntimeError("Failed to install into the isolated preview profile")
    flags = {}
    args = [*isolated, "--skip-welcome", "--skip-release-notes", "--disable-updates", "--new-window"]
    if automated:
        # This port is exclusively for the opt-in integration test. No debugging in normal previews.
        args.extend(["--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0", "--disable-gpu"])
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = subprocess.SW_HIDE
        flags["startupinfo"] = startup
    editor = await asyncio.create_subprocess_exec(str(code), *args, str(project), cwd=root, env=env, **flags)
    print(f"Preview profile: {root.name}    Project: {project}", flush=True)
    if (status := await editor.wait()):
        raise RuntimeError(f"Preview window exited unexpectedly ({status})")


async def run(args):
    code, cli = code_binaries(args.code_root)
    verify(BASE / "remote-mng-dev.vsix", HERE)
    name = "preview-" + uuid.uuid4().hex[:12]
    root = BASE / name
    server = asyncio.create_task(lab.start(root, args.lifetime))
    try:
        async with asyncio.timeout(90):
            while not (root / "ready.json").is_file():
                if server.done():
                    await server
                    raise RuntimeError("Lab did not become ready")
                await asyncio.sleep(.2)
        await desktop(root, code, cli, args.test_window)
    finally:
        if not server.done() and (root / "ready.json").is_file():
            await Client(home=root / "state", autostart=False).call("server.stop")
        if not server.done() and not (root / "ready.json").is_file():
            server.cancel()
        await server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--code-root", type=Path, help="directory containing the installed Code.exe")
    parser.add_argument("--lifetime", type=int, default=3600, help="maximum lab lifetime in seconds")
    parser.add_argument("--test-window", action="store_true", help="enable loopback CDP only for test/workbench.cjs")
    asyncio.run(run(parser.parse_args()))

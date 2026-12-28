"""Run the development VSIX on a disposable Windows Code profile and an echo-only lab."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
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


async def windows_to_wsl(args):
    """Drive a fresh WSL lab through the same Windows CLI and VSIX paths as a user."""
    if os.name != "nt" or not re.fullmatch(r"[\w][\w.() -]{0,127}", args.wsl):
        raise SystemExit("Specify the exact registered WSL distribution name on Windows.")
    if args.user and not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_.-]{0,63}", args.user):
        raise SystemExit("Invalid Linux lab user")
    code, cli = code_binaries(args.code_root) if not args.adapter else (None, None)
    if not args.adapter:
        verify(BASE / "remote-mng-dev.vsix", HERE)
    BASE.mkdir(exist_ok=True, parents=True)
    root = BASE / ("bridge-" + uuid.uuid4().hex[:12])
    prefix = [str(Path(os.environ["SystemRoot"]) / "System32/wsl.exe"), "--distribution", args.wsl]
    if args.user:
        prefix.extend(["--user", args.user])
    prefix.extend(["--cd", "/", "--exec"])
    env = {k: v for k, v in os.environ.items() if k.upper() != "WSLENV"}
    checkout = subprocess.check_output([*prefix, "/usr/bin/wslpath", "-a", "-u", str(HERE.parents[1])],
                                       env=env, creationflags=subprocess.CREATE_NO_WINDOW,
                                       stderr=subprocess.DEVNULL, timeout=20).decode("utf-8").strip()
    base = PurePosixPath(checkout)
    if not base.is_absolute():
        raise RuntimeError("Cannot locate this checkout in WSL")
    print("Bridge profile:", root.name, flush=True)
    log = (BASE / (root.name + ".log")).open("xb")
    with log:
        server = await asyncio.create_subprocess_exec(
            *prefix, str(base / ".venv-linux/bin/python"), str(base / "extensions/vscode/test/bridge_lab.py"),
            root.name, str(args.lifetime), *(["--adapter"] if args.adapter else []), env=env,
            stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW)
        complete = False
        try:
            async with asyncio.timeout(105):
                while not (root / "ready.json").exists():
                    if server.returncode is not None:
                        raise RuntimeError("WSL lab failed to start. Check its isolated log.")
                    await asyncio.sleep(.25)
            info = json.loads((root / "ready.json").read_text(encoding="utf-8"))
            if (info["project"] != str(base / ".test-state/vscode" / root.name / "工程 A")
                    or info["bridge"]["distribution"] != args.wsl
                    or (args.user and info["bridge"]["user"] != args.user)):
                raise RuntimeError("Mismatched WSL profile")
            if args.adapter:
                with (root / "adapter.log").open("xb") as report:
                    child = await asyncio.create_subprocess_exec(
                        "node", str(HERE / "test/loopback.cjs"), str(root), args.wsl, cwd=HERE,
                        env=env, stdout=report, stderr=report, creationflags=subprocess.CREATE_NO_WINDOW)
                    if await child.wait():
                        raise RuntimeError("The Windows adapter did not complete. Check the test profile's adapter.log.")
                complete = True
            else:
                if not args.test_window:
                    bridge = info["bridge"]
                    print("在预览窗口选择「指定 WSL 账户与目录…」", flush=True)
                    print("发行版", bridge["distribution"], "   Linux 账户", bridge["user"], flush=True)
                    lab_root = PurePosixPath(bridge["root"])
                    print("安装根目录", lab_root / "install", flush=True)
                    print("状态目录留空，沿用隔离安装记录。预览窗口关闭时会停止测试管理器。", flush=True)
                    print("要同时查看测试网页，请在同一 WSL 账户的私人终端运行下面的命令。请勿分享访问地址。", flush=True)
                    print(shlex.join([str(lab_root / "install/bin/rmg"), "--home", str(lab_root / "state"),
                                      "--no-autostart", "ui"]), flush=True)
                await desktop(root, code, cli, args.test_window)
                complete = (root / "desktop-roles.json").exists()
        finally:
            if server.returncode is None and root.is_dir():
                pending = root / "finish.partial"
                with pending.open("x", encoding="utf-8") as end:
                    end.write("audit" if complete else "close")
                pending.rename(root / "finish")
            result = await asyncio.wait_for(server.wait(), timeout=40)
        if result or complete and not (root / "dashboard-audit.json").exists():
            raise RuntimeError("Incomplete WSL dashboard verification. Check the lab log.")
        if complete:
            print("PASS Same WSL manager, web dashboard and Windows extension", flush=True)


async def run(args):
    if args.wsl:
        return await windows_to_wsl(args)
    if args.adapter or args.user:
        raise SystemExit("--adapter and --user require --wsl.")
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
    parser.add_argument("--wsl", help="connect a disposable Windows workspace to this WSL distribution")
    parser.add_argument("--user", help="Linux account used by the WSL lab")
    parser.add_argument("--adapter", action="store_true", help="exercise Windows to WSL without starting a desktop")
    parser.add_argument("--code-root", type=Path, help="directory containing the installed Code.exe")
    parser.add_argument("--lifetime", type=int, default=3600, help="maximum lab lifetime in seconds")
    parser.add_argument("--test-window", action="store_true", help="enable loopback CDP only for test/workbench.cjs")
    asyncio.run(run(parser.parse_args()))

"""An isolated WSL manager, a Windows project and a test-only dashboard on that exact manager."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import pwd
import re
import secrets
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import lab
from remote_mng import daemon
from remote_mng.client import Client
from remote_mng.dashboard import install_dashboard
from remote_mng.demo import definition


def read(file):
    return json.loads(file.read_text(encoding="utf-8"))


def publish(file, value):
    temporary = file.with_suffix(".partial")
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False)
    temporary.rename(file)


async def package_recipe(manager, project):
    content = definition()
    content["name"] = "Windows 本地输入包"
    content["steps"].pop()
    content["roles"].pop()
    content["roles"].append({"kind": "workspace", "key": "project", "label": "工程"})
    content["steps"][2].update(from_role="project", source="board.pkg")
    (project / "board.pkg").write_bytes(b"default")
    folder = project / "本轮 包"
    folder.mkdir()
    (folder / "board.pkg").write_bytes(b"local reviewed package")
    await lab.board_actions.save_recipe(manager.dispatch, str(project), "local", definition=content)
    params = {"project": str(project), "suite": "local", "target": "D",
              "settings": {"bindings": {"buildhost": "demo-build", "loader": "demo-loader"}}}
    recipe = await manager.dispatch("project.bind", params)
    await manager.dispatch("project.bind", {**params, "review_token": recipe["review_token"]})


async def dashboard(manager, profile, root, server, adapter):
    # The test owns this HTTP listener. Never obtain or parse a running console's access link.
    app = web.Application()
    token = secrets.token_hex(32)
    install_dashboard(app, manager, token, lambda: {"running": True, "pid": os.getpid()})
    async with TestClient(TestServer(app)) as http:
        async def api(route, data=None):
            headers = {"Authorization": "Bearer " + token, "Origin": str(http.make_url("/")).rstrip("/")}
            async with http.request("GET" if data is None else "POST", "/ui/api/" + route,
                                    headers=headers, json=data) as response:
                result = await response.json()
                if not result.get("ok"):
                    raise RuntimeError("Lab dashboard rejected request: " + str(result.get("error", {}).get("code")))
                return result["result"]

        saved = await api("workflows/save", {"definition": dict(definition(), name="来自网页的任务"),
                                             "request_id": secrets.token_hex(16)})
        info = read(root / "ready.json")
        if adapter:
            await package_recipe(manager, Path(info["project"]))
        info["bridge"] = {"root": str(root), "user": pwd.getpwuid(os.getuid()).pw_name,
                          "distribution": os.environ["WSL_DISTRO_NAME"], "webTask": saved["id"]}
        (root / "redirect").symlink_to(root / "install", target_is_directory=True)
        publish(profile / "ready.json", info)
        while not (profile / "finish").exists():
            if server.done():
                await server
                raise RuntimeError("WSL lab expired")
            await asyncio.sleep(.35)
        if (profile / "finish").read_text(encoding="utf-8") != "audit":
            return
        task = read(profile / "extension-task.json") if (profile / "extension-task.json").exists() else {
            **read(profile / "desktop-template.json"), "name": "传包与人工核对",
        }
        observed = await api("workflows/get", {"id": task["id"]})
        session = await api("sessions/" + info["session"])
        if (observed["name"] != task["name"] or observed["id"] != task["id"] or observed["id"] == saved["id"]
                or session["id"] != info["session"] or session["target"] != "lab-console" or session["state"] != "open"):
            raise RuntimeError("The dashboard did not see the editor's actual workflow or session")
        if (profile / "desktop-roles.json").exists():
            from audit_lab import verify
            await verify(root, profile)
        publish(profile / "dashboard-audit.json", {"created_by_web": saved["id"], "created_by_editor": observed["id"],
                                                   "shared_terminal": session["id"], "same_manager": True})
        print("PASS WSL dashboard read back the Windows editor task and original terminal", flush=True)


async def run(profile, lifetime, adapter):
    # Keep all manager data, private keys and the install on Linux. Only the fresh project is on Windows.
    expected = Path(__file__).resolve().parents[3] / ".test-state/vscode"
    if (not os.environ.get("WSL_DISTRO_NAME") or not re.fullmatch(r"bridge-[0-9a-f]{12}", profile)
            or not expected.is_dir() or expected.resolve() != expected):
        raise RuntimeError("Expected a dedicated Windows test profile from preview.py")
    out = expected / profile
    root = Path.home() / ".test-state/remote-mng-vscode" / profile
    if root.resolve() != root or root.exists():
        raise RuntimeError("Refusing to reuse a manager directory")
    os.umask(0o077)
    out.mkdir()
    os.environ.update(RMG_HOME=str(root / "state"), RMG_INSTALL_ROOT=str(root / "install"),
                      CLAUDE_CONFIG_DIR=str(root / "claude"), CODEX_HOME=str(root / "codex"))
    created = []
    factory = daemon.Manager

    def capture(home):
        if home != root / "state" or created:
            raise RuntimeError("Unexpected manager")
        created.append(factory(home))
        return created[0]

    with patch.object(daemon, "Manager", capture):
        server = asyncio.create_task(lab.start(root, lifetime, project_root=out))
        try:
            async with asyncio.timeout(90):
                while not (root / "ready.json").exists():
                    if server.done():
                        await server
                        raise RuntimeError("No WSL manager")
                    await asyncio.sleep(.1)
            await dashboard(created[0], out, root, server, adapter)
        finally:
            if not server.done():
                if (root / "ready.json").exists():
                    await Client(home=root / "state", autostart=False).call("server.stop")
                else:
                    server.cancel()
            await server


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("profile")
    parser.add_argument("lifetime", type=int)
    parser.add_argument("--adapter", action="store_true")
    args = parser.parse_args()
    asyncio.run(run(args.profile, args.lifetime, args.adapter))

"""Local, disposable three-role lab for an isolated Extension Development Host."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import shutil
import sys

import asyncssh
import telnetlib3

from remote_mng import __version__, board_actions, distribution
from remote_mng.client import Client
from remote_mng.config import atomic_json
from remote_mng.daemon import run as serve
from remote_mng.demo import definition, example
from remote_mng.demo_devices import _disconnect, _Server, _USER, devices
from remote_mng.session_identity import cli_source
from remote_mng.testing_simulator import CTPSimulator


async def echo(reader, writer):
    # A separate, non-executing console. TI-only devices keep their normal guards.
    try:
        writer.write("终端已连接 · 仅回显\r\nlab@board:~$ ".encode())
        while data := await reader.read(1024):
            writer.write(data.replace(b"\r", b"\r\nlab@board:~$ "))
            await writer.drain()
    except (ConnectionResetError, BrokenPipeError):
        # The disposable observer can disconnect while this echo peer is reading.
        pass
    finally:
        writer.close()


def managed_fixture(root):
    """Exercise the production launcher contract without touching an installed CLI or Skill."""
    if ".test-state" not in root.resolve().parts:
        raise ValueError("The lab must live in .test-state")
    base = root / "install"
    base.mkdir(mode=0o700)
    name = "rmg.exe" if os.name == "nt" else "rmg"
    entry = Path(sys.executable).parent / name
    version = base / "versions" / __version__
    version.mkdir(mode=0o700, parents=True)
    shutil.copy2(entry, version / name)
    home = root / "state"
    distribution._launchers(base, home)
    distribution._pointer(base, __version__)
    atomic_json(base / distribution.INSTALL_MARKER, {
        "format": 1, "managed_by": distribution.OWNER, "contracts": distribution.CONTRACTS,
        "home": str(home), "previous_version": None, "claude_dir": str(root / "claude")
    })


@asynccontextmanager
async def files(root, name):
    """Read/write SFTP sandbox, separate from the single-package demo targets."""
    directory = root / name
    directory.mkdir(mode=0o700)
    public = directory / "文件"
    public.mkdir(mode=0o700)
    (public / "样例 01.pkg").write_bytes(b"safe fixture")
    if name == "lab-sink":
        incoming = directory / "接收"
        incoming.mkdir(mode=0o700)
        (incoming / "样例 01.pkg").write_bytes(b"original fixture")
    host = asyncssh.generate_private_key("ssh-ed25519")
    client = asyncssh.generate_private_key("ssh-ed25519")
    private = root / (name + ".key")
    hosts = root / (name + ".known_hosts")
    peers = set()
    listener = await asyncssh.create_server(
        lambda: _Server(peers, client.convert_to_public()), "127.0.0.1", 0,
        config=None, server_host_keys=[host],
        sftp_factory=lambda channel: asyncssh.SFTPServer(channel, chroot=str(directory)),
        allow_pty=False, allow_scp=False, x11_forwarding=False, agent_forwarding=False,
        password_auth=False, kbdint_auth=False, host_based_auth=False, gss_auth=False, gss_kex=False,
    )
    try:
        with os.fdopen(os.open(private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
            stream.write(client.export_private_key())
        hosts.write_bytes(f"[127.0.0.1]:{listener.get_port()} ".encode() + host.export_public_key())
        yield {name: {"host": "127.0.0.1", "port": listener.get_port(), "protocol": "ssh", "username": _USER,
                      "client_keys": [str(private)], "known_hosts": str(hosts), "ssh_config": [],
                      "allowed_actions": ["transfer"], "connect_timeout": 5}}
    finally:
        listener.close()
        await _disconnect(peers)
        await listener.wait_closed()
        private.unlink(missing_ok=True)


async def start(root, lifetime, check=False, *, project_root=None):
    if ".test-state" not in root.resolve().parts:
        raise ValueError("Use a new directory under .test-state")
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    home = root / "state"
    if project_root is not None and ".test-state" not in project_root.resolve().parts:
        raise ValueError("Expected a disposable project")
    project = (project_root or root) / "工程 A"
    project.mkdir()
    (project / "fixture package.pkg").write_bytes(b"VS Code loopback")
    home.mkdir(mode=0o700)
    managed_fixture(root)
    os.environ.update(RMG_HOME=str(home), RMG_INSTALL_ROOT=str(root / "install"),
                      CLAUDE_CONFIG_DIR=str(root / "claude"))
    simulator = CTPSimulator(root / "testing")
    console = await telnetlib3.create_server("127.0.0.1", 0, shell=echo, encoding=False, timeout=0, connect_maxwait=.25)
    async with (devices(root / "devices") as targets,
                files(root, "lab-source") as source,
                files(root, "lab-sink") as sink):
        try:
            await simulator.start()
            config = simulator.document()
            config["targets"].update({**targets, **source, **sink})
            config["targets"]["lab-console"] = {"host": "127.0.0.1", "port": console.sockets[0].getsockname()[1],
                                                "protocol": "telnet", "encoding": "utf-8", "login_steps": []}
            atomic_json(home / "config.json", config)
            client = Client(home=home, autostart=False)
            client.caller = cli_source("lab-editor-agent", "回环 Agent")
            server = asyncio.create_task(serve(home))
            try:
                async with asyncio.timeout(30):
                    while not client.info():
                        if server.done():
                            await server
                        await asyncio.sleep(.05)
                sample = await example(client)
                await board_actions.save_recipe(client.call, str(project), "smoke", definition=definition())
                for target, tester in (("A", "sim-ssh"), ("B", "sim-telnet")):
                    params = {"project": str(project), "suite": "smoke", "target": target,
                              "settings": {"bindings": {"buildhost": "demo-build", "loader": "demo-loader",
                                                        "tester": tester}}}
                    preview = await client.call("project.bind", params)
                    await client.call("project.bind", {**params, "review_token": preview["review_token"]})
                deploy = definition()
                deploy["name"] = "回环演示 · 只部署并回读"
                deploy["roles"].pop()
                deploy["steps"].pop()
                await board_actions.save_recipe(client.call, str(project), "load", definition=deploy)
                params = {"project": str(project), "suite": "load", "target": "C",
                          "settings": {"bindings": {"buildhost": "demo-build", "loader": "demo-loader"}}}
                preview = await client.call("project.bind", params)
                await client.call("project.bind", {**params, "review_token": preview["review_token"]})
                selection = board_actions.selection(str(project), suite="smoke", target="A")
                run = await board_actions.execute(client.call, selection, "lab-agent-run", wait=40)
                assert run["verdict"] == "pass"
                terminal = await client.call("session.open", {"target": "lab-console", "request_id": "lab-shell",
                                                              "shared": True, "unclaimed": True})
                info = {"project": str(project), "run": run["id"], "task": sample["workflow_id"],
                        "baseline": sample["baseline"], "stale": sample["run_id"], "session": terminal["id"]}
                atomic_json(root / "ready.json", info)
                print(json.dumps({"state": "ready", "lab": str(root)}), flush=True)
                if check:
                    try:
                        child = await asyncio.create_subprocess_exec(
                            "node", str(Path(__file__).with_name("loopback.cjs").absolute()), str(root),
                        )
                        try:
                            code = await asyncio.wait_for(child.wait(), timeout=lifetime)
                        except TimeoutError:
                            child.terminate()
                            await child.wait()
                            raise
                        if code:
                            raise RuntimeError("The extension did not complete all loopback checks")
                    finally:
                        await client.call("server.stop")
                        await server
                    return
                try:
                    await asyncio.wait_for(asyncio.shield(server), lifetime)
                except TimeoutError:
                    await client.call("server.stop")
                    await server
            finally:
                if not server.done():
                    server.cancel()
                await asyncio.gather(server, return_exceptions=True)
        finally:
            console.close()
            await console.wait_closed()
            await simulator.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--lifetime", type=int, default=1800)
    parser.add_argument("--check", action="store_true", help="run the extension adapter and stop this lab")
    args = parser.parse_args()
    asyncio.run(start(args.directory.absolute(), args.lifetime, args.check))

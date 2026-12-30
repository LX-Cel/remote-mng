"""Run the real console in Chromium against an isolated foreground manager per suite."""
import asyncio
from contextlib import AsyncExitStack
import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path
import sys
import tempfile
import time

from remote_mng.client import Client
from smoke_manager import start_manager


SCRIPTS = Path(__file__).resolve().parent
SUITES = ("smoke_console_usability.cjs", "smoke_device_options.cjs", "smoke_browser_recovery.cjs",
          "smoke_workflows.cjs", "smoke_sessions.cjs", "smoke_terminal_intents.cjs",
          "smoke_file_intents.cjs", "smoke_session_freshness.cjs", "smoke_workflow_feedback.cjs", "smoke_console_layout.cjs",
          "smoke_device_groups.cjs", "smoke_ssh_recovery.cjs", "smoke_shared_terminal.cjs", "smoke_ssh_onboarding.cjs",
          "smoke_workflow_verification.cjs", "smoke_workbench.cjs", "smoke_demo.cjs",
          "smoke_workflow_capture.cjs", "smoke_workflow_templates.cjs", "smoke_workflow_environments.cjs",
          "smoke_task_home.cjs", "smoke_terminal_collaboration.cjs", "smoke_terminal_workspace.cjs",
          "smoke_terminal_reliability.cjs", "smoke_motion.cjs", "smoke_extensions.cjs")


def seed_session_history(home):
    db = sqlite3.connect(home / "state.sqlite3")
    try:
        with db:
            for index in range(151):
                record = {"id": f"archived-session-{index:03d}", "kind": "session", "target": "sessions-loopback",
                          "state": "closed", "created_at": 1700000000 + index, "updated_at": 1700000100 + index,
                          "finished_at": 1700000100 + index,
                          "created_by": {"kind": "agent", "id": "earlier-agent", "name": "历史验证"},
                          "disconnect": {"code": "update_shutdown", "at": 1700000100 + index, "update_id": "history-update"}}
                db.execute("INSERT INTO records VALUES (?,?,?)", (record["id"], "session", json.dumps(record)))
    finally:
        db.close()


def seed_readonly_history(home):
    # One older record beyond the default page in each real SQLite history.
    db = sqlite3.connect(home / "state.sqlite3")
    try:
        with db:
            for i in range(101):
                key = f"{i:03d}"
                task_id = "history-task-" + key
                task = {"id": task_id, "target": "historical-fixture", "title": "历史编译 " + key,
                        "created_at": 1700000000 + i, "sealed": False}
                db.execute("INSERT INTO taskbook_tasks VALUES (?,?)", (task_id, json.dumps(task)))
                file_id = "history-file-" + key
                entry = {"id": file_id, "kind": "transfer", "state": "succeeded", "created_at": 1700000000 + i,
                         "direction": "upload", "target": "historical-fixture", "remote_path": "/tmp/" + key}
                db.execute("INSERT INTO records VALUES (?,?,?)", (file_id, "transfer", json.dumps(entry)))
                run_id = "history-run-" + key
                run = {"id": run_id, "test": "history-smoke", "target": "historical-fixture", "state": "completed",
                       "verdict": "pass", "request_id": run_id, "target_snapshot_format": 2,
                       "created_at": 1700000000 + i, "definition_version": "v1", "parameters": {},
                       "metrics": {}, "archive_cleaned": True, "evidence": [{"event": "pass", "start": 0, "end": 10}]}
                db.execute("INSERT INTO testing_runs VALUES (?,?,?,?,?)", (run_id, run["target"], run_id, key, json.dumps(run)))
    finally:
        db.close()


def launcher_fallback(root, home, env, binary, expected):
    """Use the installed console launcher; simulate only the unavailable desktop handler."""
    from remote_mng import __version__
    from remote_mng.distribution import _launchers, _pointer

    install = root / "launcher"
    version_dir = install / "versions" / __version__
    version_dir.mkdir(parents=True)
    shutil.copy2(binary, version_dir / binary.name)
    _pointer(install, __version__)
    (install / ".remote-mng-install.json").write_text(json.dumps({"home": str(home)}), encoding="utf-8")
    _launchers(install, home)
    hooks = root / "desktop"
    hooks.mkdir()
    (hooks / "sitecustomize.py").write_text(
        "import webbrowser\ndef unavailable(url):\n    raise webbrowser.Error('desktop unavailable')\nwebbrowser.open = unavailable\n",
        encoding="utf-8")
    child_env = dict(env, PYTHONPATH=str(hooks), PYTHONIOENCODING="utf-8")
    directory = install / "bin"
    args = ([os.environ["COMSPEC"], "/d", "/c", "call", "Open remote-mng.cmd"] if os.name == "nt"
            else [str(directory / "open-console.sh")])
    run = subprocess.run(args, cwd=directory, env=child_env, stdin=subprocess.DEVNULL,
                         capture_output=True, encoding="utf-8", timeout=30)
    # Never put the access URL or raw launcher output into test logs.
    lines = run.stdout.splitlines()
    addresses = [line for line in lines if line.startswith("http://")]
    if (run.returncode or "本机管理器已就绪" not in run.stdout or "浏览器未能自动打开" not in run.stdout
            or addresses != [expected]):
        raise AssertionError("The installed launcher must retain the authenticated address after a browser error")
    return addresses[0]


async def run_suite(name, root):
    home = root / "state"
    home.mkdir(parents=True)
    env = dict(os.environ, HOME=str(root), USERPROFILE=str(root), RMG_HOME=str(home),
               RMG_SMOKE_HOME=str(home), CLAUDE_CONFIG_DIR=str(root / "claude"))
    env.setdefault("RMG_PLAYWRIGHT_MODULE", str(SCRIPTS / "browser/node_modules/playwright"))
    binary = Path(sys.executable).with_name("rmg.exe" if os.name == "nt" else "rmg")
    manager = await start_manager(binary, home, root, env)
    client = Client(home, autostart=False)
    listener = None
    peers = set()
    received = bytearray()

    async def terminal(reader, writer):
        peers.add(writer)
        try:
            if name == "smoke_motion.cjs":
                writer.write("开发板已就绪 · 中文终端\r\n".encode())
            writer.write(b"local console fixture\r\nfixture# ")
            await writer.drain()
            while chunk := await reader.read(4096):
                received.extend(chunk)
        finally:
            peers.discard(writer)
            writer.close()

    fixtures = AsyncExitStack()
    try:
        env["RMG_UI_URL"] = (await client.call("server.ui"))["url"]
        if name == "smoke_motion.cjs":
            listener = await asyncio.start_server(terminal, "127.0.0.1", 0)
            env["RMG_MOTION_LOOPBACK_PORT"] = str(listener.sockets[0].getsockname()[1])
        if name == "smoke_console_usability.cjs":
            env["RMG_UI_URL"] = await asyncio.to_thread(launcher_fallback, root, home, env, binary, env["RMG_UI_URL"])
        if name == "smoke_extensions.cjs":
            from smoke_extension_fixtures import extension_fixtures
            env["RMG_SMOKE_CLI"] = str(binary)
            extension_fixtures(home, root)
        if name == "smoke_workflows.cjs":
            env["RMG_SMOKE_CLI"] = str(binary)
        if name in {"smoke_workflow_feedback.cjs", "smoke_workbench.cjs", "smoke_workflow_templates.cjs",
                    "smoke_workflow_capture.cjs", "smoke_workflow_environments.cjs", "smoke_task_home.cjs"}:
            from smoke_workflow_devices import workflow_devices
            env.update(await fixtures.enter_async_context(workflow_devices(client, root)))
        if name == "smoke_workbench.cjs":
            from remote_mng.session_identity import cli_source
            agent = Client(home, autostart=False)
            agent.caller = cli_source("smoke-workbench")
            for target, command in (("compiler", "build-ctp"), ("receiver", "load-ctp")):
                op = await agent.call("exec.start", {"target": target, "command": command})
                receipt = await agent.call("operation.wait", {"id": op["id"], "wait": 5})
                assert receipt["state"] == "succeeded"
        if name == "smoke_console_layout.cjs":
            from smoke_activity_device import activity_device
            await fixtures.enter_async_context(activity_device(client, root))
            await client.call("session.open", {"target": "sessions-loopback"})
        if name in {"smoke_console_layout.cjs", "smoke_workflow_verification.cjs", "smoke_demo.cjs",
                    "smoke_workflow_templates.cjs"}:
            from remote_mng.testing_simulator import CTPSimulator
            simulator = CTPSimulator(root / "test-simulator")
            fixtures.push_async_callback(simulator.close)
            await simulator.start()
            simulated = simulator.document()
            await client.call("target.put", {"name": "sim-ssh", "config": simulated["targets"]["sim-ssh"]})
            definition = simulated["testing"]["definitions"]["sim-prbs"]
            definition["allowed_targets"] = ["sim-ssh"]
            definition["parameters"]["duration"]["default"] = 0.2
            simulated["testing"]["devices"].pop("sim-telnet")
            admin = await client.call("console.call", {"action": "state"})
            await client.call("console.call", {"action": "profile.create", "params": {
                "name": "sim-ctp", "config": simulated["profiles"]["sim-ctp"],
                "expected_revision": admin["revision"], "dry_run": False}})
            testing = await client.call("test.config.get")
            await client.call("test.config.put", {"config": simulated["testing"],
                              "expected_revision": testing["revision"], "dry_run": False})
        if name == "smoke_demo.cjs":
            from urllib.parse import urlsplit
            from remote_mng.demo import example
            from remote_mng.demo_devices import devices
            targets = await fixtures.enter_async_context(devices(root / "devices"))
            for target, cfg in targets.items():
                await client.call("target.put", {"name": target, "config": cfg})
            result = await example(client)
            url = urlsplit(env["RMG_UI_URL"])
            env["RMG_UI_URL"] = url._replace(query="view=operations&run=" + result["run_id"]).geturl()
        if name in {"smoke_workflow_verification.cjs", "smoke_workflow_templates.cjs"}:
            project = root / "build"
            project.mkdir()
            env["RMG_SMOKE_PROJECT"] = str(project)
        if name == "smoke_console_layout.cjs":
            from remote_mng import updates
            # Exercise the separate updater and its real stylesheet without starting an update.
            directory = updates._directory(home, create=True)
            record = {"id": "a" * 32, "pid": os.getpid(), "worker_started": updates.process_stamp(os.getpid()),
                      "worker_instance": "layout-fixture", "state": "queued", "created_at": time.time(),
                      "plan": {"action": "update"}, "events": []}
            updates.dist._json(directory / f"update-{record['id']}.json", record)
            monitor = await updates._monitor(home, record)
            fixtures.push_async_callback(monitor.cleanup)
            env["RMG_LAYOUT_MONITOR"] = updates._read(directory / f"monitor-{record['id']}.json")["url"]
        if name in ("smoke_browser_recovery.cjs", "smoke_extensions.cjs"):
            listener = await asyncio.start_server(terminal, "127.0.0.1", 0)
            config = {"protocol": "telnet", "shell": "unknown", "host": "127.0.0.1",
                      "port": listener.sockets[0].getsockname()[1], "allowed_actions": ["session", "check"]}
            sessions = []
            test_targets = ("palette",) if name == "smoke_extensions.cjs" else ("receipt-a", "receipt-b")
            for target in test_targets:
                await client.call("target.put", {"name": target, "config": config})
                sessions.append((await client.call("session.open", {"target": target}))["id"])
            env["RMG_SMOKE_SESSIONS"] = json.dumps(sessions)
            if name == "smoke_extensions.cjs":
                initial_targets = await client.call("target.list")
            else:
                seed_readonly_history(home)
        if name in ("smoke_shared_terminal.cjs", "smoke_workflow_capture.cjs",
                    "smoke_terminal_collaboration.cjs", "smoke_terminal_workspace.cjs"):
            from smoke_shared_terminal import shared_terminal
            shared_env, verify_shared_input = await fixtures.enter_async_context(
                shared_terminal(client, root, binary, collaboration=name == "smoke_terminal_collaboration.cjs",
                                workspace=name == "smoke_terminal_workspace.cjs"))
            env.update(shared_env)
            if name == "smoke_terminal_workspace.cjs":
                command = f'"{sys.executable}" "{SCRIPTS / "fixtures" / "codeagent.py"}"'
                info = await client.call("agent.profile.inspect", {"command": command})
                saved = await client.call("agent.profile.save", {
                    "command": command, "fingerprint": info["fingerprint"], "confirmed": True,
                    "name": "本机离线测试", "mode": "batch", "timeout": 20, "set_default": True})
                env["RMG_SMOKE_LOCAL_AGENT"] = saved["profile"]["id"]
        if name == "smoke_ssh_onboarding.cjs":
            import asyncssh

            class OnboardingServer(asyncssh.SSHServer):
                def begin_auth(self, username):
                    return False

            async def prompt(process):
                process.stdout.write("alias-ready> ")
                await process.stdin.read()

            key = asyncssh.generate_private_key("ssh-ed25519")
            server = await fixtures.enter_async_context(await asyncssh.create_server(
                OnboardingServer, "127.0.0.1", 0, server_host_keys=[key], process_factory=prompt))
            port = server.get_port()
            ssh_config = root / ".ssh"
            ssh_config.mkdir(exist_ok=True)
            (ssh_config / "config").write_text(
                f"Host lab-1380 lab-390\n  HostName 127.0.0.1\n  Port {port}\n  User tester\n", encoding="utf-8")
            (ssh_config / "known_hosts").write_text(
                f"[127.0.0.1]:{port} {key.export_public_key().decode()}", encoding="utf-8")
            env["RMG_SSH_ONBOARD_PORT"] = str(port)
        if name == "smoke_ssh_recovery.cjs":
            import asyncssh

            class LoopbackSSH(asyncssh.SSHServer):
                def begin_auth(self, username):
                    return False

            class PasswordSSH(LoopbackSSH):
                def begin_auth(self, username):
                    return True

                def password_auth_supported(self):
                    return True

                def validate_password(self, username, password):
                    return username == "fixture" and password == "loopback-only"

            file_root = root / "file-channel"
            (file_root / "tmp").mkdir(parents=True)
            (file_root / "tmp" / "独立文件通道.txt").write_text("sample", encoding="utf-8")
            file_key = asyncssh.generate_private_key("ssh-ed25519")
            sftp = await fixtures.enter_async_context(await asyncssh.create_server(
                LoopbackSSH, "127.0.0.1", 0, server_host_keys=[file_key],
                sftp_factory=lambda chan: asyncssh.SFTPServer(chan, chroot=str(file_root))))
            env["RMG_SMOKE_FILE_FINGERPRINT"] = file_key.get_fingerprint()

            class FileGateway(PasswordSSH):
                def connection_requested(self, dest_host, dest_port, orig_host, orig_port):
                    return dest_host == "127.0.0.1" and dest_port == sftp.get_port()

            hop_key = asyncssh.generate_private_key("ssh-ed25519")
            gateway = await fixtures.enter_async_context(await asyncssh.create_server(
                FileGateway, "127.0.0.1", 0, server_host_keys=[hop_key]))
            file_hosts = root / "file-gateway-hosts"
            file_hosts.write_bytes(b"".join(
                f"[127.0.0.1]:{server.get_port()} ".encode() + key.export_public_key()
                for server, key in [(gateway, hop_key), (sftp, file_key)]))
            env["RMG_GATEWAY_PORT"] = str(gateway.get_port())

            async def resumed_prompt(process):
                process.stdout.write("recovered-ready> ")
                await process.stdin.read()

            old_key, new_key = (asyncssh.generate_private_key("ssh-ed25519") for _ in range(2))
            ssh = await fixtures.enter_async_context(await asyncssh.create_server(
                PasswordSSH, "127.0.0.1", 0, server_host_keys=[old_key], process_factory=resumed_prompt))
            port = ssh.get_port()
            known_hosts = root / "previous-known-hosts"
            previous = f"[127.0.0.1]:{port} {old_key.export_public_key().decode()}"
            known_hosts.write_text(previous, encoding="utf-8")
            await client.call("target.put", {"name": "restart-loopback", "config": {
                "protocol": "ssh", "host": "127.0.0.1", "port": port, "username": "fixture",
                "known_hosts": str(known_hosts), "ssh_config": [], "client_keys": [],
                "transfer": {"host": "127.0.0.1", "port": sftp.get_port(), "username": "file-only",
                             "known_hosts": str(root / "unverified-files"), "client_keys": []}}})
            await client.call("target.put", {"name": "z-file-hop", "config": {
                "host": "127.0.0.1", "port": port, "username": "terminal",
                "known_hosts": str(known_hosts), "ssh_config": [], "client_keys": [],
                "transfer": {"host": "127.0.0.1", "port": sftp.get_port(), "username": "file-only",
                             "known_hosts": str(file_hosts), "client_keys": [],
                             "jump": {"host": "127.0.0.1", "port": gateway.get_port(), "username": "fixture",
                                      "known_hosts": str(file_hosts), "ssh_config": [], "client_keys": []}}}})
            ssh.update(server_host_keys=[new_key])
            env.update(RMG_SMOKE_OLD_FINGERPRINT=old_key.get_fingerprint(),
                       RMG_SMOKE_NEW_FINGERPRINT=new_key.get_fingerprint())
        if name == "smoke_device_groups.cjs":
            listener = await asyncio.start_server(terminal, "127.0.0.1", 0)
            await client.call("target.put", {"name": "sample-bmc", "config": {
                "protocol": "telnet", "shell": "unknown", "host": "127.0.0.1",
                "port": listener.sockets[0].getsockname()[1]}})
            await client.call("target.put", {"name": "sample-main", "config": {
                "protocol": "ssh", "host": "127.0.0.2", "username": "fixture"}})
            long_target = ("edge-collector-" + "x" * 80)[:74] + "-v6-01"
            long_ipv6 = "0000:0000:0000:0000:0000:0000:0000:0001"
            await client.call("target.put", {"name": long_target, "config": {
                "protocol": "ssh", "host": long_ipv6, "port": 65535, "username": "fixture"}})
            await client.call("target.put", {"name": "边缘采集备用节点" * 10, "config": {
                "protocol": "ssh", "host": "127.0.0.3", "username": "fixture"}})
            env.update(RMG_SMOKE_LONG_TARGET=long_target, RMG_SMOKE_IPV6=long_ipv6)
            group_session = await client.call("session.open", {"target": "sample-bmc"})
            view = await client.call("target.environment", {"target": "sample-bmc"})
            group_binding = view["target_generation"], view["target_config_fingerprint"]
        if name == "smoke_sessions.cjs":
            from smoke_activity_device import activity_device
            marker, gate, deliveries = await fixtures.enter_async_context(activity_device(client, root))

            async def independent_agent(identifier, label, *args):
                process = await asyncio.create_subprocess_exec(str(binary), "--home", str(home), "--json",
                    "--client-id", identifier, "--client-name", label, *args, env=env,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
                output, _ = await process.communicate()
                if process.returncode:
                    raise RuntimeError("Isolated Agent CLI operation failed")
                return json.loads(output)

            sessions = await asyncio.gather(independent_agent("agent-build", "Build Agent", "session", "open", "sessions-loopback"),
                                            independent_agent("agent-debug", "Debug Agent", "session", "open", "sessions-loopback"))
            command = await independent_agent("agent-build", "Build Agent", "exec", "sessions-loopback", marker, "--timeout", "120")
            env.update(RMG_SMOKE_SESSIONS=json.dumps([record["id"] for record in sessions]),
                       RMG_SMOKE_COMMAND_ID=command["id"], RMG_SMOKE_RELEASE_COMMAND=str(gate))
            seed_session_history(home)
        if name == "smoke_terminal_intents.cjs":
            from smoke_terminal_intents import terminal_intents
            verify_commands = await fixtures.enter_async_context(terminal_intents(client, root, env, binary))
        if name == "smoke_terminal_reliability.cjs":
            from smoke_terminal_reliability import stalled_ssh
            verify_shells = await fixtures.enter_async_context(stalled_ssh(client, root))
        if name == "smoke_file_intents.cjs":
            from smoke_file_intents import start_file_fixture
            file_server = await start_file_fixture(client, root)
            fixtures.push_async_callback(file_server.wait_closed)
            fixtures.callback(file_server.close)
        if name == "smoke_session_freshness.cjs":
            env["RMG_SMOKE_CLI"] = str(binary)
            listener = await asyncio.start_server(terminal, "127.0.0.1", 0)
            await client.call("target.put", {"name": "freshness-loopback", "config": {
                "protocol": "telnet", "shell": "unknown", "host": "127.0.0.1",
                "port": listener.sockets[0].getsockname()[1], "allowed_actions": ["session", "check"]}})
        args = ["--passphrase-vault"] if name == "smoke_console_usability.cjs" else []
        proc = await asyncio.create_subprocess_exec("node", str(SCRIPTS / name), *args, cwd=root, env=env)
        try:
            await asyncio.wait_for(proc.wait(), timeout=200)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        if proc.returncode:
            raise RuntimeError(f"{name} exited with status {proc.returncode}")
        if name == "smoke_extensions.cjs":
            assert await client.call("target.list") == initial_targets, "Adapter proposals cannot change targets"
        if name == "smoke_console_layout.cjs":
            assert len(simulator.starts) == 1, "Viewing the historic test must not submit it again"
        if name == "smoke_workflow_verification.cjs":
            assert len(simulator.starts) == len(set(simulator.starts)) == 3, "Only matching builds may reach testing"
        if name == "smoke_demo.cjs":
            assert len(simulator.starts) == len(set(simulator.starts)) == 2
        if name == "smoke_ssh_recovery.cjs":
            assert known_hosts.read_text(encoding="utf-8") == previous
            targets = await client.call("target.list", {})
            checked = {entry["name"]: entry["config"] for entry in targets}
            assert Path(checked["restart-loopback"]["known_hosts"]).is_relative_to(home / "known-hosts")
            hop = checked["z-file-hop"]
            assert hop["transfer"]["jump"]["password_ref"].startswith("memory:")
            assert not hop.get("password_ref") and not hop["transfer"].get("password_ref")
        if name == "smoke_device_groups.cjs":
            session = await client.call("session.get", {"id": group_session["id"]})
            assert session["state"] == "open" and session["target"] == "sample-bmc"
            view = await client.call("target.environment", {"target": "sample-bmc"})
            assert (view["target_generation"], view["target_config_fingerprint"]) == group_binding
        if name == "smoke_sessions.cjs":
            assert deliveries == [marker], "Reading sessions, activity and logs must never resend the command"
        if name == "smoke_terminal_intents.cjs":
            verify_commands()
        if name == "smoke_terminal_reliability.cjs":
            verify_shells()
        if name == "smoke_motion.cjs":
            assert not received, "Opening a shared terminal must never send automatic input"
        if name in ("smoke_shared_terminal.cjs", "smoke_terminal_collaboration.cjs", "smoke_terminal_workspace.cjs"):
            verify_shared_input()
        if name == "smoke_browser_recovery.cjs" and received.count(b"receipt-once") != 1:
            raise AssertionError("The loopback device must receive the original input exactly once")
    finally:
        if listener:
            listener.close()
        for peer in tuple(peers):
            peer.close()
        if listener:
            # Python 3.12+ waits for accepted connections too. Close the fixture
            # peers before waiting for the listener, while the manager is live.
            await listener.wait_closed()
        try:
            try:
                await client.call("server.stop")
            finally:
                await fixtures.aclose()
        finally:
            try:
                await asyncio.wait_for(asyncio.to_thread(manager.wait, 15), 20)
            finally:
                if manager.poll() is None:
                    manager.terminate()
                    await asyncio.to_thread(manager.wait, 10)


async def main():
    suites = sys.argv[1:] or SUITES
    if any(name not in SUITES for name in suites):
        raise SystemExit("Choose one of: " + ", ".join(SUITES))
    output = SCRIPTS.parent / ".test-state"
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="chromium-", dir=output) as directory:
        for name in suites:
            await run_suite(name, Path(directory) / name.removesuffix(".cjs"))
    if not sys.argv[1:]:
        # Only the local fixture belongs in CI. Live model use is always explicit.
        proc = await asyncio.create_subprocess_exec(sys.executable, str(SCRIPTS / "smoke_agent_cli.py"))
        if await proc.wait():
            raise RuntimeError("Local Agent browser checks failed")


if __name__ == "__main__":
    asyncio.run(main())

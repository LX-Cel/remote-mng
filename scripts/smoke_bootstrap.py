"""Verify the foreground installer using real frozen packages and managers.

Uses isolated personal directories and the exact previous release supplied by CI.
The downloadable shell launchers have separate transport/parser regression tests.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import zipfile

from remote_mng.client import Client
from remote_mng.distribution import MANIFEST
from smoke_manager import foreground_mode, start_manager

from remote_mng.runtime import subprocess_environment, wait_process_exit


async def smoke(build_result, previous_build_result, offline_installer_result=None):
    build = json.loads(build_result.read_text(encoding="utf-8"))
    previous = json.loads(previous_build_result.read_text(encoding="utf-8"))
    executable = "rmg.exe" if os.name == "nt" else "rmg"
    candidate = build_result.parent / "onedir/rmg" / executable
    offline = None
    if offline_installer_result:
        offline = json.loads(offline_installer_result.read_text(encoding="utf-8"))
        if (offline["version"] != build["version"] or offline["platform"] != build["platform"]
                or hashlib.sha256(Path(offline["artifact"]).read_bytes()).hexdigest() != offline["sha256"]):
            raise AssertionError("Offline installer differs from its pinned build result")
    for item in (build, previous):
        if hashlib.sha256(Path(item["artifact"]).read_bytes()).hexdigest() != item["sha256"]:
            raise AssertionError("Input artifact differs from its pinned checksum")
    if previous["version"] == build["version"] or previous["platform"] != build["platform"]:
        raise AssertionError("Bootstrap acceptance needs an earlier package for this platform")
    with zipfile.ZipFile(build["artifact"]) as archive:
        manifest = json.loads(archive.read(MANIFEST))
    for name, digest in manifest["files"].items():
        if hashlib.sha256((candidate.parent / name).read_bytes()).hexdigest() != digest:
            raise AssertionError("The executed candidate differs from the verified ZIP")
    checks = []
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="rmg bootstrap 中文 ' ") as temporary:
        base = Path(temporary).resolve()
        profile = base / "isolated profile"
        profile.mkdir()
        contexts = []
        foreground = None
        log = None

        def environment(home, claude):
            env = subprocess_environment(independent=True)
            env["RMG_HOME"] = str(home)
            env.pop("CLAUDE_CONFIG_DIR", None)
            if claude is not None:
                env["CLAUDE_CONFIG_DIR"] = str(claude)
            env["HOME"] = env["USERPROFILE"] = str(profile)
            env["LOCALAPPDATA"] = str(profile / "Local")
            env["APPDATA"] = str(profile / "Roaming")
            env["XDG_CONFIG_HOME"] = str(profile / ".config")
            env.pop("ZDOTDIR", None)
            env["PATH"] = str(Path(os.environ["SystemRoot"]) / "System32") if os.name == "nt" else "/usr/bin:/bin"
            if offline:
                # A release transport call fails immediately; actual external
                # HTTP also has a closed proxy. Loopback manager checks remain.
                env["RMG_RELEASE_TRANSPORT"] = "offline-smoke-forbids-release-transport"
                for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
                    env[name] = "http://127.0.0.1:1"
                env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1,localhost,::1"
                env["UV_OFFLINE"] = "1"
            return env

        async def invoke(binary, home, claude, *arguments, explicit_home=True, expect=0):
            command = [str(binary), "--json"]
            if explicit_home:
                command.extend(["--home", str(home)])
            command.extend(map(str, arguments))
            result = await asyncio.to_thread(subprocess.run, command, cwd=base, env=environment(home, claude),
                capture_output=True, stdin=subprocess.DEVNULL, timeout=240,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            if result.returncode != expect:
                raise AssertionError(f"Bootstrap invocation failed {arguments[:2]}: {result.stdout.decode(errors='replace')}; {result.stderr.decode(errors='replace')}")
            return json.loads(result.stdout.decode("utf-8"))

        async def install(home, root, claude, *, explicit):
            arguments = [] if offline else ["bootstrap", build["artifact"], "--sha256", build["sha256"],
                         "--repository", "LX-Cel/remote-mng", "--tag", "v" + build["version"], "--preview"]
            if foreground_mode():
                arguments.append("--no-start")
            if explicit:
                arguments.extend(["--install-dir", str(root), "--claude-dir", str(claude)])
            default = home if explicit else base / "must not create default state"
            program = Path(offline["artifact"]) if offline else candidate
            result = await invoke(program, default, claude, *arguments, explicit_home=explicit)
            assert result["state"] == "succeeded", result
            if not explicit:
                assert not default.exists(), "The owned installation marker must retain the original state directory"
            return result

        async def snapshot(binary, home, claude):
            task = await invoke(binary, home, claude, "task", "create", "bootstrap-history",
                                "--title", "Retain identity across installation", "--target", "local-fixture")
            user = claude / "remote-mng/USER.md"
            user.parent.mkdir(exist_ok=True)
            user.write_text("Keep these personal instructions.\n", encoding="utf-8")
            return task, user

        async def verify(binary, home, claude, task, user):
            assert (await invoke(binary, home, claude, "task", "get", task["id"]))["id"] == task["id"]
            assert user.read_text(encoding="utf-8") == "Keep these personal instructions.\n"
            status = await invoke(binary, home, claude, "server", "status")
            skill = await invoke(binary, home, claude, "skill", "status", "--claude-dir", claude)
            assert status["version"] == build["version"]
            assert skill["integrity"] == "verified" and skill["package_version"] == build["version"]
            if offline:
                update = await invoke(binary, home, claude, "update", "status")
                assert update["delivery"] == "offline"
                checked = await invoke(binary, home, claude, "update", "check", expect=1)
                assert checked["state"] == "blocked" and checked["network_checked"] is False
                assert any(item["code"] == "offline_update_required" for item in checked["blockers"])
            return status

        async def verify_optional_connections():
            # The actual frozen launchers must work independent of the caller's
            # PATH, profile and current directory, including across stdio.
            from mcp.client.session import ClientSession
            from mcp.client.stdio import StdioServerParameters, stdio_client

            home, root = (base / "core only" / name for name in ("state", "program"))
            contexts.append(home)
            source = [] if offline else ["bootstrap", build["artifact"], "--sha256", build["sha256"],
                                        "--repository", "LX-Cel/remote-mng", "--tag", "v" + build["version"], "--preview"]
            program = Path(offline["artifact"]) if offline else candidate
            ambient = base / "core only" / "ambient Claude profile"
            result = await invoke(program, home, ambient, *source, "--install-dir", root, "--no-start")
            assert result["state"] == "succeeded", result
            binary = root / "versions" / build["version"] / executable
            setup = await invoke(binary, home, ambient, "setup")
            assert setup["skill"]["integrity"] == "not_selected"
            assert not ambient.exists() and not (profile / ".claude").exists() and not (profile / ".agents").exists()
            await start_manager(binary, home, base, environment(home, None))
            before = await invoke(binary, home, None, "server", "status")
            custom = base / "Other Agent's 自定义" / "skills"
            result = await invoke(program, home, None, *source, "--install-dir", root, "--no-start",
                                  "--agent", "claude-code", "--agent", "codex", "--agent", "opencode",
                                  "--agent", "hermes", "--skill-dir", custom)
            assert result["state"] == "succeeded" and result["action"] == "unchanged", result
            connections = result["agent_connections"]
            assert len(connections) == 5 and all(row["state"] == "configured" and row["bound_home"] == str(home)
                                                for row in connections), connections
            custom_skill = custom / "remote-mng" / "SKILL.md"
            command = json.loads(custom_skill.read_text(encoding="utf-8").split("```json\n", 1)[1].splitlines()[0])
            assert command[-2:] == ["--home", str(home)]
            process = await asyncio.to_thread(subprocess.run, [*command, "--json", "target", "list"],
                                              cwd=base, env=environment(base / "unrelated home", None),
                                              capture_output=True, timeout=30)
            assert process.returncode == 0, process.stderr.decode("utf-8", errors="replace")
            json.loads(process.stdout.decode("utf-8"))
            guide = await invoke(binary, home, None, "agent", "instructions")
            config = guide["mcp"]
            params = StdioServerParameters(command=config["command"], args=config["args"], cwd=str(base),
                                           env=environment(base / "unrelated home", None))
            async with asyncio.timeout(40):
                async with stdio_client(params) as streams:
                    async with ClientSession(*streams) as session:
                        identity = await session.initialize()
                        assert identity.server_info.name == "remote-mng"
                        targets = await session.call_tool("target_list", {})
                        assert not targets.is_error, targets
            assert not (base / "unrelated home").exists()
            result = await invoke(binary, home, None, "agent", "disconnect", "claude-code")
            assert result["state"] == "not_connected"
            result = await invoke(binary, home, None, "agent", "status")
            states = {entry["id"]: entry["state"] for entry in result["hosts"]}
            assert states["claude-code"] == "not_connected" and states["codex"] == "configured"
            custom_row = next(entry for entry in result["hosts"] if entry["kind"] == "custom")
            assert custom_row["skill_dir"] == str(custom_skill.parent) and states[custom_row["id"]] == "configured"
            assert (await invoke(binary, home, None, "server", "status"))["pid"] == before["pid"]
            checks.append("core-only installer, selected Agent Skills, custom directory and bound stdio MCP retain the running manager")

        try:
            await verify_optional_connections()
            home, root, claude = (base / "fresh" / name for name in ("state", "custom program", "Claude config"))
            contexts.append(home)
            installed = await install(home, root, claude, explicit=True)
            assert installed["action"] == "installed"
            binary = root / "versions" / build["version"] / executable
            if foreground_mode():
                await start_manager(binary, home, base, environment(home, claude))
            task, user = await snapshot(binary, home, claude)
            before = await verify(binary, home, claude, task, user)
            repeated = await install(home, root, claude, explicit=False)
            assert repeated["action"] == "unchanged"
            after = await verify(binary, home, claude, task, user)
            assert after["pid"] == before["pid"]
            checks.append("fresh install and repeat retain custom directories, manager PID, task and USER.md")

            home, root, claude = (base / "previous release" / name for name in ("state", "custom program", "Claude config"))
            contexts.append(home)
            await invoke(candidate, home, claude, "distribution", "install", previous["artifact"],
                         "--sha256", previous["sha256"], "--install-dir", root, "--claude-dir", claude)
            binary = root / "versions" / previous["version"] / executable
            log = (base / "previous-manager.log").open("wb")
            foreground = subprocess.Popen([str(binary), "--home", str(home), "server", "run"],
                cwd=base, env=environment(home, claude), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            client = Client(home, autostart=False)
            for _ in range(200):
                info = client.info()
                if info and await client.healthy(info):
                    break
                if foreground.poll() is not None:
                    raise AssertionError("The owned previous-release foreground manager exited")
                await asyncio.sleep(0.1)
            else:
                raise AssertionError("The previous-release manager was not ready")
            task, user = await snapshot(binary, home, claude)
            if foreground_mode():
                await client.request(info, "server.stop", timeout=10)
                await asyncio.to_thread(foreground.wait, 15)
            upgraded = await install(home, root, claude, explicit=False)
            assert upgraded["action"] == "updated"
            if foreground_mode():
                await start_manager(root / "versions" / build["version"] / executable, home, base, environment(home, claude))
            await verify(root / "versions" / build["version"] / executable, home, claude, task, user)
            assert (root / "current-version").read_text().strip() == build["version"]
            if foreground_mode():
                checks.append(f"stopped {previous['version']} upgraded to {build['version']}; foreground manager verified history, USER.md and Skill")
            else:
                checks.append(f"idle actual {previous['version']} to {build['version']} upgrade restores manager and retains history, USER.md and verified Skill")
        finally:
            for home in contexts:
                client = Client(home, autostart=False)
                info = client.info()
                if info and await client.healthy(info):
                    await client.request(info, "server.stop", timeout=10)
                    assert await wait_process_exit(info["pid"], timeout=15), "An owned smoke manager did not stop"
            if foreground and foreground.poll() is None:
                await asyncio.to_thread(foreground.wait, timeout=15)
            if log:
                log.close()
                (build_result.parent / "bootstrap-previous-manager.log").write_bytes((base / "previous-manager.log").read_bytes())
    result = {"state": "passed", "platform": build["platform"], "version": build["version"],
              "previous_version": previous["version"], "artifact_sha256": build["sha256"],
              "previous_sha256": previous["sha256"], "checks": checks, "seconds": round(time.monotonic() - started, 2)}
    if offline:
        result.update(offline_installer_sha256=offline["sha256"], release_transport_forbidden=True,
                      external_http_proxy="closed loopback port", update_delivery="offline")
    filename = "offline-installer-smoke-result.json" if offline else "bootstrap-smoke-result.json"
    (build_result.parent / filename).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-result", type=Path, required=True)
    parser.add_argument("--previous-build-result", type=Path, required=True)
    parser.add_argument("--offline-installer-result", type=Path,
                        help="Run the self-contained installer with external release transport forbidden")
    arguments = parser.parse_args()
    try:
        asyncio.run(smoke(arguments.build_result.resolve(), arguments.previous_build_result.resolve(),
                          arguments.offline_installer_result.resolve() if arguments.offline_installer_result else None))
    except BaseException as error:
        failure = {"state": "failed", "error_type": type(error).__name__, "message": str(error)}
        filename = "offline-installer-smoke-result.json" if arguments.offline_installer_result else "bootstrap-smoke-result.json"
        (arguments.build_result.parent / filename).write_text(json.dumps(failure, indent=2) + "\n", encoding="utf-8")
        raise

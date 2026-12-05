"""Real isolated uv -> frozen updater handoff, source upgrade and offline rollback.

The predecessor is current source rebuilt at a synthetic version compatible with
the saved device identity format. gh serves only the supplied local release assets.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import closing
from importlib import metadata
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from urllib.parse import parse_qs, urlsplit

import aiohttp

from remote_mng import updates
from remote_mng import source_updates
from remote_mng.client import Client
from remote_mng.runtime import subprocess_environment, wait_process_exit
from managed_run import ManagedRun
from managed_run_processes import fixture_idle, record_completion, recover_tests
from smoke_update import digest, terminate_owned_terminal


FIXTURE_VERSION = "0.10.99"


def fixture_wheel(root, base):
    project = base / "fixture-source"
    project.mkdir()
    shutil.copytree(root / "src/remote_mng", project / "src/remote_mng", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for name in ("README.md", "LICENSE", "pyproject.toml"):
        shutil.copyfile(root / name, project / name)
    config = project / "pyproject.toml"
    config.write_text(re.sub(r'(?m)^version = "[^"]+"', f'version = "{FIXTURE_VERSION}"', config.read_text(encoding="utf-8"), count=1), encoding="utf-8")
    init = project / "src/remote_mng/__init__.py"
    init.write_text(re.sub(r'__version__ = "[^"]+"', f'__version__ = "{FIXTURE_VERSION}"', init.read_text(encoding="utf-8")), encoding="utf-8")
    process = subprocess.run([sys.executable, "-m", "build", "--wheel", "--outdir", str(base / "fixture-wheels"), str(project)],
                             capture_output=True, timeout=90)
    if process.returncode:
        raise RuntimeError("Could not build the isolated predecessor wheel")
    return base / "fixture-wheels" / f"remote_mng-{FIXTURE_VERSION}-py3-none-any.whl"


def dependency_snapshot(base):
    """Snapshot only installed runtime dependencies, excluding editable project code."""
    from packaging.requirements import Requirement
    wheelhouse = base / "dependency-wheels"
    wheelhouse.mkdir()
    queue = [(Requirement(value), {""}) for value in metadata.distribution("remote-mng").requires or []]
    packages, extras = {}, {}
    while queue:
        requirement, parent_extras = queue.pop()
        if requirement.marker and not any(requirement.marker.evaluate({"extra": extra}) for extra in parent_extras):
            continue
        name = source_updates._normal(requirement.name)
        selected_extras = set(requirement.extras) | {""}
        if name in packages and selected_extras.issubset(extras[name]):
            continue
        package = metadata.distribution(name)
        packages[name] = package
        extras[name] = extras.get(name, set()) | selected_extras
        queue.extend((Requirement(value), extras[name]) for value in package.requires or [])
    for package in packages.values():
        source_updates._wheel_snapshot(package, Path(package.locate_file("")).absolute(), Path(sys.prefix).absolute(), wheelhouse)
    return wheelhouse


def gh_fixture(base, build):
    directory = base / "gh-fixture"
    directory.mkdir()
    assets = {Path(build["artifact"]).name: str(Path(build["artifact"]).resolve()),
              build["wheel"]["asset"]: str(Path(build["wheel"]["path"]).resolve())}
    release = {"tag_name": "v" + build["version"], "draft": False, "prerelease": False, "body": "Local source upgrade smoke fixture",
               "assets": [{"name": name, "digest": "sha256:" + digest(Path(path))} for name, path in assets.items()]}
    script = directory / "fixture.py"
    script.write_text("import json,pathlib,shutil,sys\n" + f"assets={assets!r}\nrelease={release!r}\nbase=pathlib.Path({str(base)!r})\n"
                      "args=sys.argv[1:]\n"
                      "if args == ['api','--hostname','github.com','repos/smoke-fixture/remote-mng/releases/latest']:\n"
                      "    print(json.dumps(release))\n"
                      "elif len(args)==9 and args[:5]==['release','download',release['tag_name'],'--repo','smoke-fixture/remote-mng'] and args[5]=='--pattern' and args[7]=='--dir' and args[6] in assets:\n"
                      "    destination=pathlib.Path(args[8]).resolve()\n"
                      "    assert destination.is_relative_to(base.resolve())\n"
                      "    shutil.copyfile(assets[args[6]], destination/args[6])\n"
                      "else: raise SystemExit('Only the pinned local release fixture is permitted')\n", encoding="utf-8")
    if os.name == "nt":
        (directory / "gh.cmd").write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    else:
        import shlex
        launcher = directory / "gh"
        launcher.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(script))} \"$@\"\n")
        launcher.chmod(0o700)
    return directory


def file_snapshot(directory):
    """Hash installed bytes; Python's incidental bytecode cache is not package state."""
    return {path.relative_to(directory).as_posix(): digest(path)
            for path in directory.rglob("*")
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"}


def assert_process_block(record, home):
    """Accept only the explicit pre-mutation process-creation containment result."""
    error = record.get("error", {})
    details = error.get("details", {})
    assert record.get("state") == "blocked" and error.get("code") == "update_blocked", error
    from smoke_manager import verify_hosted_restriction
    blockers = details.get("blockers", [])
    verify_hosted_restriction(blockers)
    assert len(blockers) == 1 and blockers[0].get("code") == "independent_process_unavailable", blockers
    assert details.get("installation_changed") is False
    phases = [event["state"] for event in record.get("events", [])]
    assert not set(phases) & {"quiescing", "activating", "verifying", "recovering"}, phases
    assert not any(key in record for key in ("backup", "activation", "recovery", "daemon_was_running"))
    assert not (home / "runtime/update-switch.json").exists(), "A preflight block must not leave a maintenance gate"
    assert not (Path(record["source_prepared"]["work"]) / "source-activation.json").exists(), "uv mutation was attempted"
    return blockers[0]


def accepted_report(report, expect_process_block=False):
    expected = "passed_blocked_safely" if expect_process_block else "passed"
    return (report.get("state") == expected and not report.get("cleanup", {}).get("error")
            and not report.get("cleanup", {}).get("active_updates_retained"))


def assert_fixture_plan(plan, base, home, claude, install_dir, python):
    """Reject a default/user installation before any update can be submitted."""
    installation = plan.get("installation", {})
    assert installation.get("kind") == "uv_tool", "Smoke selected a non-fixture installation"
    assert Path(installation.get("prefix", "")).absolute() == python.parent.parent.absolute(), "Smoke selected another Python environment"
    for key, expected in (("home", home), ("claude_dir", claude), ("install_dir", install_dir)):
        actual = Path(plan.get(key, "")).absolute()
        assert actual == expected.absolute() and actual.resolve().is_relative_to(base.resolve()), f"Smoke {key} escaped its fixture"


async def smoke(build_result, dependency_wheels=None, *, expect_process_block=False, cleanup_preview=False):
    root = Path(__file__).resolve().parents[1]
    recovered = recover_tests(root, "source-worker", preview=cleanup_preview)
    for summary in recovered:
        if summary["state"] != "already-clean":
            print(json.dumps(summary, ensure_ascii=True), file=sys.stderr)
    with ManagedRun.create(root, "source-worker") as run:
        report_path = run.evidence / "result.json"
        try:
            report = await _smoke(run, root, build_result, dependency_wheels, expect_process_block)
        except BaseException as exc:
            report_path.write_text(json.dumps({
                "state": "interrupted" if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt)) else "failed",
                "error_type": type(exc).__name__,
            }) + "\n", encoding="utf-8")
            raise
        report["evidence"] = str(run.evidence)
        report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        if not report["cleanup"].get("error") and not report["cleanup"].get("active_updates_retained"):
            try:
                record_completion(run, report["state"])
                if fixture_idle(run.scratch):
                    summary = run.finish(outcome=report["state"], preview=cleanup_preview)
                    report["cleanup"].update(storage=summary, fixture_retained=run.scratch.exists())
                else:
                    report["cleanup"]["storage_warning"] = "Isolated processes or runtime locks remain active"
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                report["cleanup"]["storage_warning"] = str(exc)
        return report


async def _smoke(run, root, build_result, dependency_wheels, expect_process_block):
    from remote_mng import distribution, skill_install
    original_install = distribution._root()
    original_skill = skill_install._paths(None)[2]
    monitored = [original_install / "current-version", original_install / ".remote-mng-install.json",
                 original_install / ".remote-mng-launchers.json", original_skill / ".remote-mng-install.json"]
    def outside_snapshot():
        return {str(path): digest(path) if path.is_file() else None for path in monitored}
    outside_before = outside_snapshot()
    base = run.scratch
    build = json.loads(build_result.read_text(encoding="utf-8"))
    assert digest(Path(build["artifact"])) == build["sha256"]
    assert digest(Path(build["wheel"]["path"])) == build["wheel"]["sha256"]
    dependency_wheels = dependency_wheels or await asyncio.to_thread(dependency_snapshot, base)
    assert dependency_wheels.is_dir()
    predecessor = await asyncio.to_thread(fixture_wheel, root, base)
    shim = gh_fixture(base, build)
    home, claude, tools_dir = base / "home", base / "Claude settings", base / "uv-tools"
    home.mkdir()
    profile, install_dir = base / "isolated-profile", base / "unused-standalone"
    profile.mkdir()
    env = subprocess_environment(independent=True)
    env.update(HOME=str(profile), USERPROFILE=str(profile), LOCALAPPDATA=str(profile / "Local"), APPDATA=str(profile / "Roaming"))
    env["RMG_RELEASE_TRANSPORT"] = "gh"
    uv = shutil.which("uv")
    assert uv
    env.update(UV_TOOL_DIR=str(tools_dir), UV_TOOL_BIN_DIR=str(base / "uv-bin"), UV_NO_CONFIG="1",
               UV_OFFLINE="1", UV_NO_INDEX="1", UV_FIND_LINKS=str(dependency_wheels),
               UV_CACHE_DIR=str(base / "uv-cache"), CLAUDE_CONFIG_DIR=str(claude), RMG_HOME=str(home))
    env["PATH"] = str(shim) + os.pathsep + str(Path(uv).parent) + os.pathsep + env.get("PATH", "")
    process = await asyncio.to_thread(subprocess.run, [uv, "tool", "install", "--python", sys._base_executable, str(predecessor)], env=env,
                                      capture_output=True, timeout=120)
    assert process.returncode == 0, "Isolated uv predecessor installation failed"
    python = tools_dir / "remote-mng" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    ids, endpoint_history = set(), {}
    result = {"state": "running", "fixture": str(base), "predecessor": f"current-source fixture {FIXTURE_VERSION}",
              "version": build["version"], "archive_sha256": build["sha256"], "wheel_sha256": build["wheel"]["sha256"],
              "global_install_changed": None, "release_transport": "local pinned fixture", "dependency_installation_offline": True,
              "real_uv_and_workers": True, "expect_process_block": expect_process_block, "checks": []}

    async def invoke(*args):
        if args and args[0] == "update":
            args = (*args, "--install-dir", str(install_dir), "--claude-dir", str(claude))
        command = [str(python), "-P", "-m", "remote_mng", "--home", str(home), "--json", *map(str, args)]
        process = await asyncio.to_thread(subprocess.run, command, env=env, cwd=base, capture_output=True, timeout=90)
        try:
            value = json.loads(process.stdout.decode("utf-8"))
        except ValueError:
            raise AssertionError(f"Source CLI returned invalid JSON for {args[:2]}, exit {process.returncode}") from None
        if process.returncode:
            error = value.get("error", {})
            raise AssertionError(f"Source CLI {args[:2]} failed: {error.get('code', value.get('state'))}: {error.get('message', '')}")
        return value

    async def observe(update_id):
        ids.add(update_id)
        directory = home / "runtime/updates"
        deadline = time.monotonic() + 200
        async with aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=2)) as http:
            while time.monotonic() < deadline:
                record = json.loads((directory / f"update-{update_id}.json").read_text(encoding="utf-8"))
                endpoint_path = directory / f"monitor-{update_id}.json"
                if endpoint_path.exists():
                    endpoint = json.loads(endpoint_path.read_text(encoding="utf-8"))
                    parsed = urlsplit(endpoint["url"])
                    assert parsed.hostname == "127.0.0.1"
                    token = parse_qs(parsed.fragment)["token"][0]
                    try:
                        async with http.get(f"http://{parsed.netloc}/update/api/status", headers={"Authorization": "Bearer " + token}) as response:
                            payload = await response.json()
                            assert response.status == 200 and payload["ok"]
                            endpoint_history.setdefault(update_id, set()).add((parsed.port, endpoint["pid"]))
                    except (aiohttp.ClientError, TimeoutError):
                        pass  # The old endpoint closes as the frozen worker takes ownership.
                if record["state"] in updates.TERMINAL:
                    return record
                await asyncio.sleep(0.1)
        raise AssertionError("Source update did not reach a terminal state")

    async def stop_daemon():
        if not (home / "runtime/server.json").exists():
            return
        client = Client(home, autostart=False)
        info = client.info()
        if not info:
            raise RuntimeError("Could not verify the isolated daemon identity")
        if await client.healthy(info):
            await client.request(info, "server.stop", timeout=5)
        if not await wait_process_exit(info["pid"], timeout=15):
            raise RuntimeError("The isolated daemon is still present")

    started = time.monotonic()
    try:
        await invoke("setup", "--claude-dir", claude, "--start-daemon")
        task = await invoke("task", "create", "source-update-history", "--title", "Source update worker smoke", "--target", "fixture")
        with closing(sqlite3.connect(home / "state.sqlite3")) as database, database:
            database.execute("INSERT INTO records VALUES (?,?,?)", ("source-job-ref", "job_reference", json.dumps({"id": "source-job-ref", "job_id": "old-remote-job", "target": "fixture"})))
        personal = claude / "remote-mng/USER.md"
        personal.parent.mkdir(exist_ok=True)
        personal.write_text("Preserve this personal smoke instruction.\n")
        old_skill = (claude / "skills/remote-mng/.remote-mng-install.json").read_bytes()
        original_daemon = await invoke("server", "status")
        original_task = await invoke("task", "get", task["id"])
        old_skill_files = file_snapshot(claude / "skills/remote-mng")
        old_install_files = file_snapshot(python.parent.parent)
        plan = await invoke("update", "check", "--repository", "smoke-fixture/remote-mng")
        assert_fixture_plan(plan, base, home, claude, install_dir, python)
        assert plan["state"] == "ready", plan.get("blockers")
        submitted = await invoke("update", "--plan-id", plan["id"], "--wait", "--wait-timeout", "180")
        assert submitted.get("wait_skipped"), "The original uv CLI must exit to release its own runtime"
        upgraded = await observe(submitted["id"])
        assert upgraded.get("handoff_from_pid") and await wait_process_exit(upgraded["handoff_from_pid"], timeout=1)
        assert len(endpoint_history[upgraded["id"]]) >= 2, "Did not observe both source and frozen monitor endpoints"
        if expect_process_block and upgraded["state"] == "blocked":
            blocker = assert_process_block(upgraded, home)
            assert (await invoke("runtime-info"))["version"] == FIXTURE_VERSION
            after = await invoke("server", "status")
            assert after["pid"] == original_daemon["pid"] and after["version"] == FIXTURE_VERSION and after["update"]["ready"]
            skill = await invoke("skill", "status", "--claude-dir", claude)
            assert skill["package_version"] == FIXTURE_VERSION and skill["integrity"] == "verified"
            assert file_snapshot(python.parent.parent) == old_install_files, "The installed uv package or dependency bytes changed"
            assert file_snapshot(claude / "skills/remote-mng") == old_skill_files, "Managed Skill bytes changed"
            assert (await invoke("task", "get", task["id"])) == original_task
            assert personal.read_text() == "Preserve this personal smoke instruction.\n"
            with closing(sqlite3.connect(home / "state.sqlite3")) as database:
                saved = json.loads(database.execute("SELECT data FROM records WHERE id='source-job-ref'").fetchone()[0])
            assert saved == {"id": "source-job-ref", "job_id": "old-remote-job", "target": "fixture"}
            result["checks"].append("Real source worker handed off to frozen worker; the explicit independent-process preflight block occurred before quiescing, uv mutation or a maintenance gate")
            result["checks"].append("Original live daemon PID and version, every non-bytecode uv installation file, exact managed Skill, task, job reference and USER.md were retained")
            result.update(state="passed_blocked_safely", update_state="blocked", expected_blocker=blocker["code"],
                          winerror=blocker.get("winerror"), retained_daemon_pid=after["pid"],
                          upgrade_id=upgraded["id"], task_id=task["id"],
                          support_scope={"update": "blocked_before_mutation", "full_upgrade_and_rollback": "not_completed_in_this_host_context"})
            return result
        assert upgraded["state"] == "succeeded", upgraded.get("error")
        assert (await invoke("runtime-info"))["version"] == build["version"]
        assert (await invoke("skill", "status", "--claude-dir", claude))["package_version"] == build["version"]
        assert (await invoke("task", "get", task["id"]))["id"] == task["id"]
        assert (await invoke("server", "status"))["version"] == build["version"]
        result["checks"].append("Real original uv CLI exited; source updater prepared and exited; frozen updater changed monitor endpoint, installed new wheel and restarted manager")
        submitted = await invoke("update", "rollback", "--to-version", FIXTURE_VERSION, "--wait")
        assert submitted.get("wait_skipped")
        rolled_back = await observe(submitted["id"])
        assert rolled_back["state"] == "rolled_back", rolled_back.get("error")
        assert (await invoke("runtime-info"))["version"] == FIXTURE_VERSION
        assert (await invoke("server", "status"))["version"] == FIXTURE_VERSION
        assert (await invoke("task", "get", task["id"]))["id"] == task["id"]
        assert (claude / "skills/remote-mng/.remote-mng-install.json").read_bytes() == old_skill
        assert personal.read_text() == "Preserve this personal smoke instruction.\n"
        with closing(sqlite3.connect(home / "state.sqlite3")) as database:
            saved = json.loads(database.execute("SELECT data FROM records WHERE id='source-job-ref'").fetchone()[0])
        assert saved["job_id"] == "old-remote-job"
        result["checks"].append("Real offline snapshot rollback restored predecessor and exact Skill; task and remote job IDs and USER.md retained")
        result.update(state="passed", upgrade_id=upgraded["id"], rollback_id=rolled_back["id"], task_id=task["id"])
    except Exception as exc:
        result.update(state="failed", error={"type": type(exc).__name__, "message": str(exc)})
    finally:
        active = []
        try:
            records = [json.loads(path.read_text(encoding="utf-8")) for path in (home / "runtime/updates").glob("update-*.json")]
            active = [record["id"] for record in records if record["state"] not in updates.TERMINAL]
            if not active:
                await stop_daemon()
                for record in records:
                    executable = record.get("updater_command", [None])[0]
                    if executable and record.get("pid"):
                        worker_image = Path(executable).resolve()
                        if not worker_image.is_relative_to(base):
                            raise RuntimeError("The isolated update worker image escaped its fixture")
                        terminate_owned_terminal(record["pid"], [worker_image])
                        if not await wait_process_exit(record["pid"], timeout=5):
                            raise RuntimeError("The isolated update worker is still present")
            result["cleanup"] = {"active_updates_retained": active, "fixture_retained": True}
        except Exception as exc:
            result["cleanup"] = {"error": str(exc), "fixture_retained": True}
        outside_after = outside_snapshot()
        result["global_install_changed"] = outside_before != outside_after
        result["outside_identity_unchanged"] = outside_before == outside_after
        if result["global_install_changed"]:
            result.update(state="failed", error={"type": "OutsideFixtureMutation", "message": "Installation identity outside the fixture changed; inspect and restore before further testing"})
        result["elapsed_seconds"] = round(time.monotonic() - started, 2)
        result["monitor_endpoints"] = {key: [{"port": port, "pid": pid} for port, pid in sorted(value)] for key, value in endpoint_history.items()}
        if (daemon_log := home / "runtime/daemon.log").is_file():
            shutil.copyfile(daemon_log, run.evidence / "daemon.log")
        if (home / "runtime/updates").is_dir():
            receipts = run.evidence / "update-receipts"
            receipts.mkdir(exist_ok=True)
            for receipt in (home / "runtime/updates").glob("update-*.json"):
                shutil.copyfile(receipt, receipts / receipt.name)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-result", required=True, type=Path)
    parser.add_argument("--dependency-wheels", type=Path, help="Existing verified wheelhouse; omitted snapshots this interpreter's installed runtime dependencies")
    parser.add_argument("--expect-process-block", action="store_true",
                        help="Explicit host diagnostic: require an independent-process preflight block preserving the live daemon and original installation; default CI requires full upgrade and rollback")
    parser.add_argument("--allow-process-block", action="store_true", help="Accept full update or the verified containment outcome on restricted runners")
    parser.add_argument("--cleanup-preview", action="store_true", help="List verified temporary files without deleting them")
    args = parser.parse_args()
    report = asyncio.run(smoke(args.build_result.resolve(), args.dependency_wheels.resolve() if args.dependency_wheels else None,
                              expect_process_block=args.expect_process_block or args.allow_process_block,
                              cleanup_preview=args.cleanup_preview))
    (args.build_result.resolve().parent / "source-worker-smoke-result.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(0 if (accepted_report(report, args.expect_process_block) or
                           (args.allow_process_block and accepted_report(report, True))) else 1)

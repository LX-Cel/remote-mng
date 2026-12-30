"""Explicit, journaled personal updates, independent of the daemon being replaced.

Release discovery only happens on an explicit check/start. Plans pin an exact
artifact and digest; status never contacts GitHub or a remote target.
"""
from __future__ import annotations

import asyncio
import hmac
from importlib import metadata, resources
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

from aiohttp import web
from filelock import FileLock, Timeout

from . import __version__, distribution as dist, skill_install
from .browser_site import start_browser_site
from .client import Client, runtime_dir
from .channels.metadata import core_version
from .errors import RemoteError
from .update_ownership import observe_worker, process_stamp
from .package_resources import UPDATE_ASSETS, UPDATE_DOCUMENT
from .runtime import (
    CONTRACTS, command_prefix, external_environment, management_home, process_context, subprocess_environment,
    wait_process_exit,
)
from .update_receipts import (
    RECEIPT_LIMIT, RECOVERY_STATES, can_recover, compact_legacy_receipts,
    database_snapshot as _database_snapshot, open_update_record, read_receipt,
    verify_original_receipt, verify_references as _verify_references, write_receipt,
)

DEFAULT_REPOSITORY = "LX-Cel/remote-mng"
TERMINAL = {"succeeded", "failed", "rolled_back", "blocked", "interrupted", "cancelled"}
PLAN_LIFETIME = 24 * 3600
MONITOR_LIFETIME = 300
_ID = re.compile(r"[0-9a-f]{32}\Z")
_TAG = re.compile(r"v([0-9]+)\.([0-9]+)\.([0-9]+)\Z")


def _id(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise RemoteError("invalid_update_id", "Use an update or plan ID returned by this installation")
    return value


def _read(path, *, optional=False):
    try:
        with open_update_record(path) as file:
            raw = file.read(RECEIPT_LIMIT + 1)
        if len(raw) > RECEIPT_LIMIT:
            raise ValueError("record too large")
        value = json.loads(raw.decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("record must be an object")
        return value
    except FileNotFoundError:
        if optional:
            return {}
        raise RemoteError("invalid_update_record", "The local update record is missing") from None
    except (OSError, ValueError, RecursionError):
        raise RemoteError("invalid_update_record", "The local update record could not be read safely") from None


def _context(home=None, install_dir=None, claude_dir=None, *, installing=False):
    frozen = getattr(sys, "frozen", False)
    if install_dir is None and not frozen and not installing:
        # A Python/uv invocation owns its interpreter environment, not an
        # unrelated standalone installation at the platform's default path.
        # In particular, never adopt that installation's home or Skill binding.
        root = dist._root(sys.prefix)
    else:
        root = None
    if install_dir is None and frozen:
        executable = Path(os.path.abspath(sys.executable))
        if executable.parent.parent.name == "versions":
            install_dir = executable.parent.parent.parent
    if root is None:
        root = dist._root(install_dir)
        home, claude_dir = dist._selected_context(root, home, claude_dir)
    elif claude_dir is None:
        legacy = skill_install.skill_status()
        bound = legacy.get("bound_command") or []
        command = command_prefix()
        if (legacy["integrity"] == "verified" and bound and bound[1:] == command[1:]
                and Path(bound[0]).resolve() == Path(command[0]).resolve()):
            claude_dir = legacy["claude_dir"]
    actual_home = management_home(home).expanduser().absolute()
    actual_claude = skill_install._paths(claude_dir)[0] if claude_dir is not None else None
    dist._safe_path(actual_home)
    return actual_home, root, actual_claude


def _directory(home, create=False):
    path = home / "runtime/updates"
    dist._safe_path(path)
    if create:
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        runtime_dir(home)
        path.mkdir(mode=0o700, exist_ok=True)
    return path


def _installation(root):
    managed = dist.installation_status(root)
    if managed["installed"]:
        return {**managed, "kind": "standalone", "origin": managed.get("source"),
                "repository": (managed.get("source") or {}).get("repository", DEFAULT_REPOSITORY)}
    kind, source = "python_environment", None
    try:
        package = metadata.distribution("remote-mng")
        raw = package.read_text("direct_url.json")
        direct = json.loads(raw) if raw else {}
        source = direct.get("url")
        if direct.get("dir_info", {}).get("editable"):
            kind = "source_checkout"
        elif (Path(sys.prefix) / "uv-receipt.toml").is_file():
            kind = "uv_tool"
    except (metadata.PackageNotFoundError, ValueError, OSError):
        pass
    result = {**managed, "installed": True, "kind": kind, "current_version": __version__,
            "origin": {"kind": kind, "configured_source": bool(source)}, "repository": DEFAULT_REPOSITORY,
            "python": str(Path(sys.executable).absolute()), "managed_installation": False}
    if kind == "uv_tool":
        from .source_updates import describe_installation
        result.update(describe_installation())
    return result


async def _daemon(home):
    if not (home / "runtime/server.json").exists():
        return {"running": False, "version": None, "update": {"ready": True, "blockers": []}}
    client = Client(home, autostart=False)
    info = client.info()
    if not info:
        return {"running": False, "version": None, "unreachable": True}
    try:
        return await client.request(info, "server.status", timeout=3)
    except RemoteError:
        if not _is_running(info.get("pid")):
            return {"running": False, "version": info.get("version"), "stale_runtime": True,
                    "update": {"ready": True, "blockers": []}}
        return {"running": False, "version": info.get("version"), "unreachable": True}


def _blockers(installation):
    blockers = []
    if installation["kind"] not in {"standalone", "uv_tool"}:
        blockers.append({"code": "source_installation", "message": "This Python installation is identified correctly; use its source update workflow or explicitly install the standalone distribution.",
                         "kind": installation["kind"]})
    elif installation["kind"] == "uv_tool" and not installation.get("source_updatable"):
        blockers.extend(installation.get("blockers") or [{"code": "source_installation", "message": "The uv tool environment could not be verified for an update."}])
    # Starting an update authorizes closing this manager's active work. Its
    # identity is verified during shutdown, after the candidate is prepared.
    return blockers


def _is_running(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        api.OpenProcess.restype = wintypes.HANDLE
        api.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = api.OpenProcess(0x00100000, False, pid)
        if not handle:
            return ctypes.get_last_error() != 87
        api.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        try:
            return api.WaitForSingleObject(handle, 0) != 0
        finally:
            api.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        try:
            if Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z":
                return False
        except (OSError, IndexError):
            pass
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _record_status(home, update_id, *, gate=None):
    directory = _directory(home)
    try:
        record = read_receipt(directory / f"update-{_id(update_id)}.json")
        owner, launching = observe_worker(directory, record, _is_running)
        if record["state"] not in TERMINAL and not (owner or launching):
            record = {**record, "state": "interrupted", "last_state": record["state"],
                      "advice": "The updater stopped before reporting completion. Inspect installed versions and use an explicit compatible rollback; remote job IDs must not be resubmitted."}
        if owner:
            monitor = _read(directory / f"monitor-{record['id']}.json", optional=True)
            if monitor.get("pid") == record.get("pid") and monitor.get("instance") == record.get("worker_instance"):
                record["monitor_url"] = monitor.get("url")
        if gate is None and record["state"] in RECOVERY_STATES:
            gate = _read(home / "runtime/update-switch.json", optional=True)
    except RemoteError as exc:
        if exc.code == "invalid_update_record":
            exc.details["update_id"] = update_id
        raise
    record["can_recover"] = can_recover(record, (gate or {}).get("id"))
    return record


async def update_status(home=None, install_dir=None, claude_dir=None, update_id=None):
    home, root, claude = _context(home, install_dir, claude_dir)
    if update_id is not None:
        return _record_status(home, update_id)
    installation = _installation(root)
    if installation["kind"] == "uv_tool":
        _source_history(home, installation)
    daemon = await _daemon(home)
    skill = dist.legacy_skill_status(claude)
    directory = _directory(home)
    history = []
    gate = _read(home / "runtime/update-switch.json", optional=True)
    if directory.is_dir():
        for path in sorted(directory.glob("update-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:20]:
            history.append(_record_status(home, path.stem.removeprefix("update-"), gate=gate))
    plan_path = directory / "latest-plan.json"
    plan = _read(plan_path) if plan_path.exists() else None
    pending = None
    if gate:
        pending = {"id": gate.get("id"), "advice": "Inspect this update and explicitly recover it before starting new work."}
        if _ID.fullmatch(str(gate.get("id", ""))) and not any(item["id"] == gate["id"] for item in history):
            history.append(_record_status(home, gate["id"], gate=gate))
    return {"installation": installation, "components": {
        "cli": {"version": __version__, "command": command_prefix()},
        "daemon": {key: daemon.get(key) for key in ("version", "running", "unreachable", "update")},
        "skill": {"version": skill.get("package_version"), "state": skill.get("integrity"),
                  "installed": skill.get("installed"), "user_extension": skill.get("user_extension")},
        "helper": {"state": "not_checked", "protocol": CONTRACTS["helper_protocol"],
                   "advice": "Remote helpers are unchanged. Run target inspect on a selected target before new durable jobs; query existing IDs first."}},
        "blockers": _blockers(installation), "activity": daemon.get("update", {}).get("blockers", []),
        "history": history, "latest_plan": plan, "pending_recovery": pending,
        "channel": update_channel(home), "delivery": update_delivery(home),
        "automatic_updates": False, "remote_checked": False, "network_checked": False}


def _gh(arguments, timeout=60):
    executable = shutil.which("gh")
    if not executable:
        raise RemoteError("gh_unavailable", "Install and authenticate GitHub CLI for release discovery, or use distribution install with a local verified artifact")
    env = external_environment()
    env["GH_HOST"] = "github.com"
    try:
        result = subprocess.run([executable, *arguments], stdin=subprocess.DEVNULL, capture_output=True,
                                timeout=timeout, env=env,
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    except (OSError, subprocess.TimeoutExpired):
        raise RemoteError("release_lookup_failed", "GitHub release lookup could not complete; retry the check when connectivity is available") from None
    if result.returncode:
        raise RemoteError("release_lookup_failed", "GitHub release lookup failed; verify repository access and gh authentication", {"exit_code": result.returncode})
    return result.stdout


def _release(repository, tag=None, channel="stable"):
    from .releases import get_release
    return get_release(repository, tag, channel=channel, gh_runner=_gh)


def _preferences(home):
    path = _directory(home) / "preferences.json"
    if not path.exists():
        return {"format": 1, "channel": "stable", "delivery": "online"}
    saved = _read(path)
    if saved.get("format") != 1 or saved.get("channel") not in {"stable", "preview"}:
        raise RemoteError("invalid_update_preferences", "The saved update channel needs inspection")
    if saved.get("delivery", "online") not in {"online", "offline"}:
        raise RemoteError("invalid_update_preferences", "The saved update delivery preference needs inspection")
    return {**saved, "delivery": saved.get("delivery", "online")}


def update_channel(home):
    return _preferences(home)["channel"]


def update_delivery(home):
    return _preferences(home)["delivery"]


def save_channel(home, channel):
    if channel not in {"stable", "preview"}:
        raise RemoteError("invalid_update_channel", "Select stable or preview")
    saved = _preferences(home)
    dist._json(_directory(home, create=True) / "preferences.json", {**saved, "channel": channel})


def save_delivery(home, delivery):
    if delivery not in {"online", "offline"}:
        raise RemoteError("invalid_update_delivery", "Select online or offline delivery")
    saved = _preferences(home)
    dist._json(_directory(home, create=True) / "preferences.json", {**saved, "delivery": delivery})


def _offline_update_blocker():
    return {"code": "offline_update_required",
            "message": "This installation uses offline packages. Copy a newer complete installer package into this environment and run its local installer; no release lookup was attempted."}


async def check_update(home=None, install_dir=None, claude_dir=None, repository=None, tag=None, channel=None):
    home, root, claude = _context(home, install_dir, claude_dir)
    current = await update_status(home, root, claude)
    installation = current["installation"]
    from .identity import DISTRIBUTION
    if DISTRIBUTION and repository and repository != "distribution/" + DISTRIBUTION["id"]:
        raise RemoteError("distribution_mismatch", "Check updates only from the configured release source")
    selected_channel = channel or update_channel(home)
    if selected_channel not in {"stable", "preview"}:
        raise RemoteError("invalid_update_channel", "Select stable or preview")
    if update_delivery(home) == "offline" or (DISTRIBUTION and DISTRIBUTION["source"] == "offline"):
        plan_id = uuid.uuid4().hex
        plan = {"id": plan_id, "plan_id": plan_id, "state": "blocked", "action": "update", "created_at": time.time(),
                "expires_at": time.time() + PLAN_LIFETIME, "current_version": installation["current_version"],
                "target_version": None, "release": None, "installation": installation,
                "channel": selected_channel, "delivery": "offline", "offline": True,
                "home": str(home), "install_dir": str(root), "claude_dir": str(claude) if claude is not None else None,
                "blockers": [*current["blockers"], _offline_update_blocker()], "network_checked": False,
                "advice": "Run the local installer from a newer complete offline package to update the program and Skill."}
        directory = _directory(home, create=True)
        dist._json(directory / f"plan-{plan_id}.json", plan)
        dist._json(directory / "latest-plan.json", plan)
        return plan
    if DISTRIBUTION:
        from .channels.source import release_for
        release = await asyncio.to_thread(release_for, DISTRIBUTION, dist.platform_tag(), tag, selected_channel)
    elif selected_channel == "stable":
        release = await asyncio.to_thread(_release, repository or installation["repository"], tag)
    else:
        release = await asyncio.to_thread(_release, repository or installation["repository"], tag, selected_channel)
    if tag and release.get("prerelease"):
        selected_channel = "preview"
    current_version = installation["current_version"]
    selected = tuple(map(int, release["version"].split(".")))
    try:
        existing = tuple(map(int, current_version.split(".")))
    except ValueError:
        existing = None
    ahead = existing is not None and selected < existing
    state = "up_to_date" if release["version"] == current_version or (ahead and tag is None) else "ready"
    blockers = list(current["blockers"])
    if installation["kind"] == "uv_tool" and not release.get("wheel"):
        blockers.append({"code": "release_wheel_unavailable", "message": "This release has no verified Python wheel for updating an existing uv tool installation."})
    if ahead and tag is not None:
        blockers.append({"code": "release_older_than_installed", "message": "Use an explicit compatible rollback for an older version."})
    if blockers and state != "up_to_date":
        state = "blocked"
    plan_id = uuid.uuid4().hex
    plan = {"id": plan_id, "plan_id": plan_id, "state": state, "action": "update", "created_at": time.time(),
            "expires_at": time.time() + PLAN_LIFETIME, "current_version": current_version,
            "target_version": release["version"], "release": release, "installation": installation,
            "ahead_of_release": ahead, "channel": selected_channel, "delivery": "online",
            "home": str(home), "install_dir": str(root), "claude_dir": str(claude) if claude is not None else None, "blockers": blockers,
            "compatibility": {"required_contracts": CONTRACTS, "checked": "candidate_preparation_required",
                              "data_migration": False, "remote_helpers_changed": False},
            "advice": "Review the pinned version and blockers, then start this plan. Compatibility and activity are checked again before switching."}
    directory = _directory(home, create=True)
    dist._json(directory / f"plan-{plan_id}.json", plan)
    dist._json(directory / "latest-plan.json", plan)
    return plan


def _spawn(command, home, update_id, *, log_name=None, external=False, purpose="worker"):
    env = external_environment() if external else subprocess_environment(independent=True)
    env["RMG_UPDATE_ID"] = update_id
    kwargs = {"stdin": subprocess.DEVNULL, "close_fds": True, "cwd": str(home), "env": env}
    if os.name == "nt":
        kwargs["creationflags"] = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP |
                                   subprocess.CREATE_NO_WINDOW | subprocess.CREATE_BREAKAWAY_FROM_JOB)
    else:
        kwargs["start_new_session"] = True
    with (_directory(home, create=True) / (log_name or f"worker-{update_id}.log")).open("ab") as log:
        try:
            return subprocess.Popen(command, stdout=log, stderr=log, **kwargs)
        except OSError as exc:
            raise RemoteError(f"update_{purpose}_start_failed", f"The independent {purpose} could not be created. Inspect the process error; when the host restricts independent processes, use a normal terminal.",
                              {"automatic_bypass": False, "spawned": False, "purpose": purpose,
                               "winerror": getattr(exc, "winerror", None), "errno": exc.errno,
                               "process_context": process_context()}) from None


async def _preflight_process(home, record, command, version, *, external=False):
    """Test the final worker's independent creation path before stopping anything.

    Candidate daemon health is checked separately. This short, read-only runtime
    probe uses exactly the production spawn flags and never changes job limits.
    It establishes creation capability, not survival after every possible host exit.
    """
    with tempfile.TemporaryDirectory(prefix="rmg-start-preflight-") as temporary:
        probe_home = Path(temporary)
        process = None
        try:
            process = _spawn([*command, "--json", "runtime-info"], probe_home, record["id"],
                             log_name="probe.log", external=external, purpose="daemon")
            code = await asyncio.to_thread(process.wait, timeout=20)
            output = _read(_directory(probe_home) / "probe.log")
            if code or output.get("version") != version:
                raise RemoteError("update_process_probe_failed", "The independent runtime probe did not report the expected version")
        except (RemoteError, subprocess.TimeoutExpired, OSError, ValueError) as exc:
            details = exc.details if isinstance(exc, RemoteError) else {}
            raise RemoteError("update_blocked", "Independent manager creation could not be verified before the update. The current program and manager were retained.",
                              {"blockers": [{"code": "independent_process_unavailable", **details}],
                               "installation_changed": False, "automatic_bypass": False}) from exc
        finally:
            if process is not None:
                if process.poll() is None:
                    process.terminate()
                    try:
                        await asyncio.to_thread(process.wait, timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        await asyncio.to_thread(process.wait, timeout=5)
                else:
                    await asyncio.to_thread(process.wait, timeout=0)
    return {"state": "passed", "scope": "independent_process_creation", "version": version}


async def start_update(home=None, install_dir=None, claude_dir=None, plan_id=None, repository=None, tag=None,
                       rollback=False, version=None, channel=None):
    home, root, claude = _context(home, install_dir, claude_dir)
    directory = _directory(home, create=True)
    if (home / "runtime/update-switch.json").exists():
        raise RemoteError("update_recovery_required", "Inspect the pending update and use update recover before starting another update",
                          {"update_id": _read(home / "runtime/update-switch.json").get("id")})
    if rollback and plan_id:
        raise RemoteError("invalid_update_plan", "Select a checked upgrade plan or a rollback, not both")
    if rollback:
        current = _installation(root)
        if current["kind"] == "uv_tool":
            _source_history(home, current)
        selected = version or current.get("previous_version")
        if not selected or selected not in current["versions"] or selected == current["current_version"]:
            raise RemoteError("rollback_unavailable", "Select a different retained compatible installed version")
        from .identity import DISTRIBUTION, ensure_same, profile_of
        candidate_dir = root / "versions" / selected
        native = current["kind"] == "standalone" and (candidate_dir / dist.MANIFEST).is_file()
        candidate = dist._manifest(candidate_dir) if DISTRIBUTION or native else {}
        if candidate:
            ensure_same(DISTRIBUTION, profile_of(candidate))
        dist._check_configuration(home, candidate, selected)
        plan = {"id": uuid.uuid4().hex, "action": "rollback", "state": "ready", "created_at": time.time(),
                "current_version": current["current_version"], "target_version": selected,
                "home": str(home), "install_dir": str(root), "claude_dir": str(claude) if claude is not None else None, "installation": current}
        if current["kind"] == "uv_tool":
            plan["source_prepared"] = _read(Path(current["source_record"]))
            plan["updater_command"] = current["updater_command"]
    elif plan_id:
        plan = _read(directory / f"plan-{_id(plan_id)}.json")
        if plan.get("id") != plan_id or plan.get("home") != str(home) or plan.get("install_dir") != str(root):
            raise RemoteError("invalid_update_plan", "This plan belongs to another installation")
        # Use the exact Skill context which was reviewed, never a new default.
        claude = Path(plan["claude_dir"]) if plan["claude_dir"] is not None else None
        if plan["expires_at"] < time.time():
            raise RemoteError("update_plan_expired", "Run a new update check before installing")
    else:
        options = {"channel": channel} if channel is not None else {}
        plan = await check_update(home, root, claude, repository, tag, **options)
    if plan["action"] == "update" and update_delivery(home) == "offline":
        raise RemoteError("offline_update_required", _offline_update_blocker()["message"],
                          {"blockers": [_offline_update_blocker()], "plan_id": plan["id"], "network_checked": False})
    if plan["state"] == "up_to_date":
        if plan.get("channel"):
            save_channel(home, plan["channel"])
        return {**plan, "state": "succeeded", "action": "unchanged", "changed": False}
    # A plan is an idempotency key, including after a successful version switch.
    # Recheck creates a new plan when an intentional retry is needed.
    for path in directory.glob("update-*.json"):
        previous = _record_status(home, path.stem.removeprefix("update-"))
        if previous.get("plan", {}).get("id") == plan["id"]:
            return previous
    installation = _installation(root)
    if installation["current_version"] != plan["current_version"]:
        raise RemoteError("update_plan_stale", "The installed version changed after this plan; check again")
    blockers = _blockers(installation)
    # An explicitly pinned lower release remains forbidden even if activity has changed.
    blockers += [b for b in plan.get("blockers", []) if b["code"] in {"release_older_than_installed", "release_wheel_unavailable", "offline_update_required"}]
    if blockers:
        raise RemoteError("update_blocked", "Resolve the update blockers before starting; no update was launched", {"blockers": blockers, "plan_id": plan["id"]})
    try:
        with FileLock(str(directory / "schedule.lock"), timeout=0):
            for path in directory.glob("update-*.json"):
                previous = _record_status(home, path.stem.removeprefix("update-"))
                if previous["state"] not in TERMINAL:
                    if previous.get("plan", {}).get("id") == plan["id"]:
                        return previous
                    raise RemoteError("update_busy", "Another update is in progress", {"id": previous["id"]})
                if previous.get("plan", {}).get("id") == plan["id"] and previous["state"] in {"succeeded", "rolled_back"}:
                    return previous
            update_id = uuid.uuid4().hex
            record = {"id": update_id, "state": "queued", "created_at": time.time(), "updated_at": time.time(),
                      "installation": plan["installation"],
                      "plan": plan, "events": [], "remote_helpers_changed": False, "data_migrated": False}
            write_receipt(directory / f"update-{update_id}.json", record)
            try:
                prefix = plan.get("updater_command") or command_prefix()
                if plan.get("source_prepared"):
                    record["source_prepared"] = plan["source_prepared"]
                    record["updater_command"] = prefix
                    write_receipt(directory / f"update-{update_id}.json", record)
                process = _spawn([*prefix, "--home", str(home), "update", "_run", "--id", update_id], home, update_id)
            except RemoteError as exc:
                _progress(home, record, "failed", error=exc.as_dict())
                raise
    except Timeout:
        raise RemoteError("update_busy", "Another caller is scheduling an update") from None
    for _ in range(100):
        result = _record_status(home, update_id)
        if result.get("monitor_url") or result["state"] in TERMINAL:
            return result
        if process.poll() is not None:
            return _progress(home, record, "failed", error={"code": "update_worker_exited", "message": "The updater exited before opening its monitor; inspect the local worker log"})
        await asyncio.sleep(0.1)
    return _record_status(home, update_id)


def foreground_record(update_id, plan, **fields):
    """Canonical ownership for synchronous installer operations."""
    now = time.time()
    return {"id": update_id, "state": "queued", "created_at": now, "updated_at": now,
            "plan": plan, "installation": plan["installation"], "events": [],
            "external_installer": True, "pid": os.getpid(), "worker_started": process_stamp(os.getpid()),
            "remote_helpers_changed": False, "data_migrated": False, **fields}


def _progress(home, record, state, **fields):
    updated = dict(record, state=state, updated_at=time.time(), **fields)
    updated["action"] = record["plan"]["action"]
    updated["events"] = [*record.get("events", []), {"state": state, "at": updated["updated_at"]}][-100:]
    write_receipt(_directory(home) / f"update-{record['id']}.json", updated)
    record.update(updated)
    return record


async def recover_update(home=None, install_dir=None, claude_dir=None, update_id=None):
    """Explicitly restore a failed update's retained original program; never replay it."""
    home, root, claude = _context(home, install_dir, claude_dir)
    original = _record_status(home, _id(update_id))
    if original["state"] not in RECOVERY_STATES:
        raise RemoteError("update_recovery_unavailable", "Only failed, blocked or interrupted update records can be recovered")
    saved = original["plan"]
    if saved["home"] != str(home) or saved["install_dir"] != str(root):
        raise RemoteError("invalid_update_plan", "The recovery record belongs to another installation")
    claude = Path(saved["claude_dir"]) if saved["claude_dir"] is not None else None
    directory = _directory(home, create=True)
    gate = home / "runtime/update-switch.json"
    pending_id = _read(gate, optional=True).get("id")
    if pending_id and pending_id not in {original["id"], original.get("recovery_of")}:
        raise RemoteError("update_busy", "A different update owns the pending switch")
    if not can_recover(original, pending_id):
        raise RemoteError("update_recovery_unavailable", "This update has no pending program restoration")
    current = _installation(root)
    source = saved["installation"]["kind"] == "uv_tool"
    if source:
        prepared = original.get("source_prepared")
        if not prepared or not original.get("updater_command"):
            raise RemoteError("update_recovery_unavailable", "The uv update stopped before preparing a recovery snapshot; inspect its unchanged installation")
        current = dict(prepared["installation"])
        target_version = next(w["version"] for w in prepared["rollback_wheels"] if w["name"].lower().replace("_", "-") == "remote-mng")
        current["current_version"] = saved["target_version"]
    else:
        target_version = saved["current_version"]
        if current["current_version"] not in {saved["current_version"], saved["target_version"]}:
            raise RemoteError("installation_changed", "A different installation has replaced this update; it will not be overwritten")
    blockers = _blockers(current)
    if blockers:
        raise RemoteError("update_blocked", "Resolve local activity or Skill changes before recovery", {"blockers": blockers})
    try:
        with FileLock(str(directory / "schedule.lock"), timeout=0):
            for path in directory.glob("update-*.json"):
                other = _record_status(home, path.stem.removeprefix("update-"))
                if other["state"] not in TERMINAL:
                    if other.get("recovery_of") == original["id"]:
                        return other
                    raise RemoteError("update_busy", "Another update is active", {"id": other["id"]})
            recovery_id = uuid.uuid4().hex
            plan = {"id": uuid.uuid4().hex, "action": "recover", "state": "ready", "created_at": time.time(),
                    "current_version": current["current_version"], "target_version": target_version,
                    "home": str(home), "install_dir": str(root), "claude_dir": str(claude) if claude is not None else None, "installation": current,
                    "restore_daemon": bool(original.get("daemon_was_running"))}
            if original.get("offline") or saved.get("offline"):
                plan["offline"] = True
            record = {"id": recovery_id, "recovery_of": original["id"], "state": "queued", "plan": plan,
                      "installation": current, "created_at": time.time(), "updated_at": time.time(), "events": [],
                      "data_migrated": False, "remote_helpers_changed": False}
            if plan.get("offline"):
                record["offline"] = True
            prefix = command_prefix()
            if source:
                record.update(source_prepared=prepared, updater_command=original["updater_command"])
                prefix = record["updater_command"]
            write_receipt(directory / f"update-{recovery_id}.json", record)
            try:
                _spawn([*prefix, "--home", str(home), "update", "_run", "--id", recovery_id], home, recovery_id)
            except RemoteError as exc:
                _progress(home, record, "failed", error=exc.as_dict())
                raise
    except Timeout:
        raise RemoteError("update_busy", "Another caller is scheduling an update") from None
    for _ in range(100):
        result = _record_status(home, recovery_id)
        if result.get("monitor_url") or result["state"] in TERMINAL:
            return result
        await asyncio.sleep(0.1)
    return _record_status(home, recovery_id)


async def _stop_for_update(home, record):
    from . import update_manager
    status = await _daemon(home)
    if not status.get("running") and not status.get("unreachable"):
        if status.get("stale_runtime"):
            client = Client(home, autostart=False)
            try:
                with FileLock(str(home / "runtime/daemon.lock"), timeout=0):
                    info = client.info()
                    if info and not _is_running(info.get("pid")) and not await client.healthy(info):
                        if client.info() == info:
                            client.info_path.unlink()
                    else:
                        raise RemoteError("update_blocked", "The manager state changed during stale runtime cleanup")
            except Timeout:
                raise RemoteError("update_blocked", "A manager still owns the stale runtime; it was not removed") from None
        return False
    client = Client(home, autostart=False)
    info = client.info()
    if not info:
        raise RemoteError("update_manager_identity", "The selected manager endpoint could not be verified")
    identity = await asyncio.to_thread(update_manager.capture_manager, home, info, record)
    children = await asyncio.to_thread(update_manager._child_processes, identity)
    _progress(home, record, "quiescing", local_executions=children)

    async def refresh_local_executions():
        def capture():
            if client.info() != info or update_manager.capture_manager(home, info, record) != identity:
                raise RemoteError("update_manager_identity", "The manager changed during shutdown preparation")
            latest = update_manager._child_processes(identity)
            if client.info() != info or update_manager.capture_manager(home, info, record) != identity:
                raise RemoteError("update_manager_identity", "The manager changed during local execution inspection")
            return latest
        latest = await asyncio.to_thread(capture)
        known = {(item["pid"], item["started"]) for item in children}
        children.extend(item for item in latest if (item["pid"], item["started"]) not in known)
        _progress(home, record, "quiescing", local_executions=children)

    receipt = None
    path = update_manager.receipt_path(home, record["id"])
    try:
        receipt = await client.request(info, "server.update.shutdown", {"update_id": record["id"]}, timeout=3)
    except RemoteError as exc:
        if exc.code in {"unknown_method", "invalid_params"}:
            receipt = await update_manager.legacy_shutdown(home, client, info, record["id"],
                                                           refresh_local_executions=refresh_local_executions)
        elif exc.code not in {"daemon_unreachable", "update_in_progress"}:
            raise
    deadline = time.monotonic() + (8 if receipt and receipt.get("mode") == "legacy" else 40)
    while not await wait_process_exit(info["pid"], timeout=0.2):
        observed = _read(path, optional=True)
        if observed and observed.get("manager_pid") == info["pid"] and observed.get("manager_started") == identity["started"]:
            receipt = observed
            _progress(home, record, "quiescing", shutdown=receipt)
        if time.monotonic() >= deadline:
            if receipt is None:
                receipt = {"id": record["id"], "update_id": record["id"], "state": "closing",
                           "manager_pid": info["pid"], "manager_started": identity["started"],
                           "started_at": time.time(), "sessions": []}
            receipt["forced_manager_stop"] = True
            update_manager.save_shutdown(home, receipt)
            await update_manager.terminate_manager(home, client, info, record, identity)
            break
        await asyncio.sleep(0.3)
    # Process exit releases all sockets. Reconcile records only after its sole
    # database writer has stopped, retaining uncertain remote outcomes.
    observed = _read(path, optional=True)
    if observed and observed.get("manager_pid") == info["pid"] and observed.get("manager_started") == identity["started"]:
        receipt = observed
    receipt = receipt or {"id": record["id"], "update_id": record["id"], "started_at": time.time(), "sessions": [],
                          "manager_pid": info["pid"], "manager_started": identity["started"]}
    await update_manager.finish_local_executions(children)
    receipt["local_executions_closed"] = len(children)
    receipt = await asyncio.to_thread(update_manager.finish_shutdown, home, receipt)
    _progress(home, record, "quiescing", shutdown=receipt,
              shutdown_history=[*record.get("shutdown_history", []), receipt])
    try:
        with FileLock(str(home / "runtime/daemon.lock"), timeout=2):
            if client.info() == info:
                client.info_path.unlink(missing_ok=True)
    except Timeout:
        raise RemoteError("update_stop_timeout", "The manager runtime is still owned by a process") from None
    return True


async def _start_daemon(home, root, record, version):
    manifest = dist._manifest(root / "versions" / version)
    executable = root / "versions" / version / manifest["executable"]
    process = _spawn([str(executable), "--home", str(home), "server", "run"], home, record["id"],
                     log_name=f"daemon-{record['id']}.log", purpose="daemon")
    client = Client(home, autostart=False)
    info = await client.wait_for_start(process)
    if not info:
        raise RemoteError("update_restart_failed", "The selected manager did not confirm startup; inspect the update's daemon log")
    status = await client.request(info, "server.status", timeout=3)
    if status.get("version") != version:
        raise RemoteError("update_daemon_mismatch", "The restarted manager is not the selected version")
    return status


async def _verify_live(home, root, claude, version, restart):
    manifest = dist._manifest(root / "versions" / version)
    command = [str(root / "versions" / version / manifest["executable"])]
    doctor = await _verify_cli(home, claude, command, version)
    if restart:
        client = Client(home, autostart=False)
        info = client.info()
        ui = await client.request(info, "server.ui", timeout=5)
        import aiohttp
        async with aiohttp.ClientSession(trust_env=False) as session:
            async with session.get(ui["url"].split("#")[0], timeout=aiohttp.ClientTimeout(total=5)) as response:
                if response.status != 200 or "<html" not in (await response.text()).lower():
                    raise RemoteError("update_verification_failed", "The restarted dashboard could not be read")
    return doctor


async def _verify_cli(home, claude, command, version, *, env=None):
    prefix = [*command, "--json", "--home", str(home), "doctor", "--claude-dir"]
    if claude is None:
        # Retained older CLIs lack a core-only doctor. Its Skill lookup is
        # read-only, and we must never give it the user's default host path.
        with tempfile.TemporaryDirectory(prefix="rmg doctor ") as empty_host:
            doctor = await asyncio.to_thread(dist._process, [*prefix, empty_host], cwd=home, env=env)
    else:
        doctor = await asyncio.to_thread(dist._process, [*prefix, str(claude)], cwd=home, env=env)
    checks = doctor.get("checks", [])
    issues = [check for check in checks if check.get("state") in {"fail", "warning"}]
    optional_only = bool(issues) and all(check.get("name") == "skill" for check in issues)
    if doctor.get("version") != version or (doctor.get("state") != "ready" and not optional_only):
        raise RemoteError("update_verification_failed", "The selected program's local doctor did not pass")
    for check in checks:
        if check.get("name") == "skill":
            check["optional"] = True
            if claude is None:
                check.update(state="not_checked", integrity="not_selected", message="Legacy Claude Code Skill is optional")
                check.pop("advice", None)
    return {**doctor, "state": "ready"}


def _verify_update_jobs(home, record, work, snapshot):
    if snapshot is not None:
        _verify_references(home, work, snapshot)
    if record.get("recovery_of"):
        original = _id(record["recovery_of"])
        verify_original_receipt(home, _directory(home) / f"update-{original}.json")


def _refresh_agent_skills(home, version, command, *, install_dir=None):
    from .agent_integrations import has_refreshable_bindings

    # Older retained releases do not implement this entry point. Their verified
    # stable launcher continues serving existing bindings after rollback.
    if tuple(map(int, version.split("."))) < (0, 28, 0):
        return []
    try:
        if not has_refreshable_bindings(home, install_dir=install_dir):
            return []
        result = dist._process([*command, "--json", "--home", str(home), "agent", "_refresh"], cwd=home)
        return result["agent_connections"]
    except (RemoteError, OSError, KeyError) as exc:
        return [{"id": "agent-skills", "label": "Agent Skills", "state": "needs_attention",
                 "error": {"code": getattr(exc, "code", "agent_refresh_failed"),
                           "message": "Open Agent settings to check the existing Skill bindings"}}]


async def _execute(home, record):
    plan = record["plan"]
    root = Path(plan["install_dir"])
    claude = Path(plan["claude_dir"]) if plan["claude_dir"] is not None else None
    options = {"install_dir": root, "home": home, "claude_dir": claude}
    prior = _installation(root)
    if prior["current_version"] != plan["current_version"]:
        raise RemoteError("update_plan_stale", "The selected installation changed before the updater started")
    work = _directory(home) / f"work-{record['id']}"
    dist._safe_path(work)
    work.mkdir(mode=0o700, exist_ok=True)
    _progress(home, record, "preparing")
    # Prepare the retained version too: recovery must not rely on downloading.
    previous = await dist.prepare_rollback(version=prior["current_version"], **options)
    if plan["action"] in {"rollback", "recover"}:
        prepared = await dist.prepare_rollback(version=plan["target_version"], **options)
    else:
        release = plan["release"]
        archive = work / release["asset"]
        _progress(home, record, "downloading")
        if not archive.exists():
            if record.get("offline") or plan.get("offline"):
                raise RemoteError("offline_artifact_missing", "The cached offline package is missing. Copy the complete installer package again; no download was attempted.",
                                  {"network_checked": False, "installation_changed": False})
            from .identity import DISTRIBUTION
            if DISTRIBUTION:
                from .channels.source import download
                await asyncio.to_thread(download, DISTRIBUTION, release, archive)
            else:
                await asyncio.to_thread(dist.download_release, release["repository"], release["tag"], release["asset"], release["sha256"], archive)
        _progress(home, record, "preparing")
        source = {key: release[key] for key in ("repository", "tag", "asset", "sha256")}
        prepared = await dist.prepare_artifact(archive, release["sha256"], source=source, **options)
        if prepared["version"] != plan["target_version"]:
            raise RemoteError("invalid_release", "The prepared version does not match the reviewed plan")
    switch = home / "runtime/update-switch.json"
    lock = FileLock(str(home / "runtime/startup.lock"), timeout=0)
    try:
        lock.acquire()
    except Timeout:
        raise RemoteError("update_blocked", "A manager startup is in progress; retry after it completes") from None
    was_running, switched, quiesced, clear_gate = False, False, False, False
    snapshot = None
    try:
        status = await _daemon(home)
        blockers = _blockers(_installation(root))
        if blockers:
            raise RemoteError("update_blocked", "Local activity changed while preparing the update", {"blockers": blockers})
        if _installation(root)["current_version"] != plan["current_version"]:
            raise RemoteError("update_plan_stale", "Another installer changed the current version")
        # A stopped, explicitly --no-start foreground installation never detaches a daemon.
        # Decide under the startup lock so a newly arrived live manager still gets both probes.
        restart_required = bool(status.get("running") or status.get("unreachable") or plan.get("restore_daemon"))
        if restart_required or not (record.get("external_installer") and plan.get("restore_daemon") is False):
            checks = []
            for candidate in (previous, prepared):
                executable = Path(candidate["directory"]) / candidate["manifest"]["executable"]
                checks.append(await _preflight_process(home, record, [str(executable)], candidate["version"]))
            _progress(home, record, "preparing", process_preflight=checks)
        # A device may have been edited since the plan was created. Reject
        # incompatible switches while the current manager can still serve it.
        dist._check_configuration(home, prepared["manifest"], plan["target_version"])
        was_running = restart_required
        _progress(home, record, "quiescing", daemon_was_running=was_running)
        dist._json(switch, {"id": record["id"], "created_at": time.time()})
        await _stop_for_update(home, record)
        quiesced = True
        snapshot = await asyncio.to_thread(_database_snapshot, home, work)
        _progress(home, record, "activating", backup=snapshot)
        activated = await dist.activate_prepared(prepared, expected_current_version=prior["current_version"], **options)
        switched = True
        _progress(home, record, "verifying", activation=activated)
        if was_running:
            await _start_daemon(home, root, record, plan["target_version"])
        doctor = await _verify_live(home, root, claude, plan["target_version"], was_running)
        # Query local references without contacting targets or replaying commands.
        await asyncio.to_thread(_verify_update_jobs, home, record, work, snapshot)
        await _release_manager(home)
        clear_gate = True
        from .command_install import install_command
        command = await asyncio.to_thread(install_command, root)
        compatibility = core_version(prepared["manifest"], plan["target_version"])
        bindings = await asyncio.to_thread(_refresh_agent_skills, home, compatibility,
                                           [str(Path(prepared["directory"]) / prepared["manifest"]["executable"])],
                                           install_dir=root)
        _progress(home, record, "rolled_back" if plan["action"] == "rollback" else "succeeded",
                  version=plan["target_version"], daemon_restarted=was_running, doctor=doctor,
                  command_integration=command, agent_connections=bindings,
                  retained_job_references=snapshot["job_reference_count"],
                  advice="Open a new Agent conversation to load updated Skills. Existing durable job IDs are retained; query them before submitting new work.")
    except BaseException as exc:
        if quiesced or was_running:
            _progress(home, record, "recovering")
            try:
                if not switched and _installation(root)["current_version"] != prior["current_version"]:
                    raise RemoteError("installation_changed", "Another installer changed the selected version; automatic recovery will not replace it")
                if switched:
                    await _stop_for_update(home, record)
                    await dist.activate_prepared(previous, expected_current_version=plan["target_version"], **options)
                if was_running:
                    # A failed activation might already have restored the pointer.
                    if not (await _daemon(home)).get("running"):
                        await _start_daemon(home, root, record, prior["current_version"])
                await _verify_live(home, root, claude, prior["current_version"], was_running)
                await asyncio.to_thread(_verify_update_jobs, home, record, work, snapshot)
                await _release_manager(home)
                record["recovery"] = {"state": "restored", "version": prior["current_version"], "database_restored": False}
                clear_gate = True
            except BaseException:
                record["recovery"] = {"state": "needs_attention", "version": dist.installation_status(root).get("current_version"),
                                      "advice": "Inspect the retained program and local update logs, then explicitly roll back or restart. No database backup was automatically restored."}
        else:
            clear_gate = True
        raise exc
    finally:
        # Re-enable normal startup even after a recorded failure. A process crash
        # leaves the gate behind, so an interrupted switch requires inspection.
        try:
            if clear_gate and switch.exists() and _read(switch).get("id") == record["id"]:
                switch.unlink()
        finally:
            lock.release()


async def _release_manager(home):
    status = await _daemon(home)
    if status.get("running") and status.get("update", {}).get("maintenance"):
        client = Client(home, autostart=False)
        await client.request(client.info(), "server.update.cancel", timeout=5)


async def _monitor(home, record):
    token = secrets.token_urlsafe(40)
    headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
               "X-Frame-Options": "DENY", "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'"}

    @web.middleware
    async def boundary(request, handler):
        address = request.transport.get_extra_info("sockname")
        host = f"127.0.0.1:{address[1]}"
        if (request.headers.get("Host") != host or request.headers.get("Origin") not in (None, f"http://{host}")
                or request.method not in {"GET", "HEAD"}):
            return web.json_response({"ok": False}, status=403, headers=headers)
        if request.path.startswith("/update/api/") and not hmac.compare_digest(request.headers.get("Authorization", "").encode(), ("Bearer " + token).encode()):
            return web.json_response({"ok": False}, status=401, headers=headers)
        try:
            response = await handler(request)
        except RemoteError as exc:
            response = web.json_response({"ok": False, "error": {"code": exc.code, "message": "Update state could not be read; inspect the local update record"}}, status=400)
        except web.HTTPException as exc:
            response = web.json_response({"ok": False, "error": {"code": "monitor_request_rejected", "message": "Unsupported monitor request"}}, status=exc.status)
        except Exception:
            response = web.json_response({"ok": False, "error": {"code": "internal_error", "message": "Update status is temporarily unavailable"}}, status=500)
        response.headers.update(headers)
        return response

    async def static(request):
        name = request.match_info.get("asset", UPDATE_DOCUMENT)
        content = resources.files("remote_mng").joinpath("assets/dashboard", name).read_bytes()
        return web.Response(body=content, content_type=UPDATE_ASSETS[name], charset="utf-8")

    async def status(request):
        from .console_http import public_console_result

        value = dict(_record_status(home, record["id"]))
        if value["state"] in TERMINAL and (home / "runtime/server.json").exists():
            client = Client(home, autostart=False)
            try:
                value["console_url"] = (await client.request(client.info(), "server.ui", timeout=2))["url"]
            except (RemoteError, TypeError):
                pass
        return public_console_result(value)

    app = web.Application(middlewares=[boundary])
    app.router.add_get("/update/", static)
    asset_names = "|".join(re.escape(name) for name in UPDATE_ASSETS if name != UPDATE_DOCUMENT)
    app.router.add_get(f"/update/{{asset:{asset_names}}}", static)
    app.router.add_get("/update/api/status", status)
    runner = web.AppRunner(app, access_log=None)
    try:
        await runner.setup()
        await start_browser_site(runner)
        port = runner.addresses[0][1]
        dist._json(_directory(home) / f"monitor-{record['id']}.json",
                   {"url": f"http://127.0.0.1:{port}/update/#token={token}", "pid": os.getpid(),
                    "instance": record.get("worker_instance")})
    except BaseException:
        await runner.cleanup()
        raise
    return runner


async def run_worker(home, update_id, *, monitor_lifetime=None):
    home = Path(home).expanduser().absolute()
    directory = _directory(home, create=True)
    record = read_receipt(directory / f"update-{_id(update_id)}.json")
    if record["state"] in TERMINAL:
        return record
    # The source parent deliberately releases this lock immediately after
    # spawning its successor; tolerate scheduling the successor first.
    handoff = bool(record.get("source_prepared") and record.get("handoff_from_pid") and getattr(sys, "frozen", False))
    lock = FileLock(str(directory / "worker.lock"), timeout=10 if handoff else 0)
    try:
        lock.acquire()
    except Timeout:
        # A duplicate worker must not overwrite the active owner's journal.
        return {"id": record["id"], "state": "blocked", "error": {"code": "update_busy", "message": "Another updater owns this home"}}
    monitor = None
    handed_off = False
    try:
        try:
            await asyncio.to_thread(compact_legacy_receipts, directory)
            record = read_receipt(directory / f"update-{_id(update_id)}.json")
            if record["state"] in TERMINAL:
                return record
            _progress(home, record, "queued", pid=os.getpid(), worker_started=process_stamp(os.getpid()),
                      worker_instance=uuid.uuid4().hex)
            monitor = await _monitor(home, record)
            if record["plan"]["installation"]["kind"] == "uv_tool":
                if not getattr(sys, "frozen", False) and not record.get("external_installer"):
                    await _prepare_source_worker(home, record)
                    _progress(home, record, "handoff", handoff_from_pid=os.getpid())
                    process = _spawn([*record["updater_command"], "--home", str(home), "update", "_run", "--id", record["id"]], home, record["id"])
                    lock.release()
                    for _ in range(200):
                        endpoint = _read(directory / f"monitor-{record['id']}.json")
                        if endpoint.get("pid") == process.pid:
                            handed_off = True
                            # Let an already-open page follow the new endpoint.
                            await asyncio.sleep(5)
                            break
                        if process.poll() is not None:
                            break
                        await asyncio.sleep(0.1)
                    if not handed_off:
                        raise RemoteError("update_handoff_failed", "The independent source updater did not become ready; the uv installation is unchanged")
                else:
                    parent = record.get("handoff_from_pid")
                    if parent and not await wait_process_exit(parent, timeout=20):
                        raise RemoteError("update_handoff_failed", "The previous uv updater has not exited; replacement was not attempted")
                    await _execute_source(home, record)
            else:
                await _execute(home, record)
        except RemoteError as exc:
            _progress(home, record, "blocked" if exc.code in {"update_blocked", "skill_conflict"} else "failed", error=exc.as_dict())
        except asyncio.CancelledError:
            _progress(home, record, "interrupted", advice="Inspect this update's recorded phase and recovery before retrying; do not resubmit remote jobs.")
            raise
        except Exception:
            _progress(home, record, "failed", error={"code": "update_failed", "message": "The update could not complete; inspect its state and recovery result"})
        if record.get("state") == "succeeded" and record["plan"].get("channel"):
            save_channel(home, record["plan"]["channel"])
        if record.get("state") == "succeeded" and record["plan"].get("delivery"):
            save_delivery(home, record["plan"]["delivery"])
        lock.release()
        if monitor and not handed_off:
            # An old uv interpreter must not keep its environment locked after
            # preparation failed; the durable journal remains queryable.
            lifetime = (monitor_lifetime if monitor_lifetime is not None else
                        5 if record["plan"]["installation"]["kind"] == "uv_tool" and not getattr(sys, "frozen", False) else MONITOR_LIFETIME)
            await asyncio.sleep(lifetime)
    finally:
        lock.release()
        if monitor:
            await monitor.cleanup()
    return record


def _source_history(home, installation):
    path = _directory(home) / "source-install.json"
    if not path.exists():
        return
    saved = _read(path)
    if saved.get("prefix") != installation.get("prefix") or saved.get("version") != installation.get("current_version"):
        return
    installation.update(previous_version=saved.get("previous_version"),
                        versions=[v for v in (saved.get("version"), saved.get("previous_version")) if v],
                        repository=saved.get("source", {}).get("repository", DEFAULT_REPOSITORY),
                        origin=saved.get("source"), source_record=saved.get("source_record"),
                        updater_command=saved.get("updater_command"))


async def _prepare_source_worker(home, record):
    from . import source_updates
    plan = record["plan"]
    work = _directory(home) / f"work-{record['id']}"
    dist._safe_path(work)
    work.mkdir(mode=0o700, exist_ok=True)
    release = plan["release"]
    archive = work / release["asset"]
    _progress(home, record, "downloading")
    await asyncio.to_thread(dist.download_release, release["repository"], release["tag"], release["asset"], release["sha256"], archive)
    candidate = work / "updater"
    candidate.mkdir(mode=0o700)
    manifest = await asyncio.to_thread(dist._extract, archive, release["sha256"], candidate)
    if manifest["version"] != plan["target_version"]:
        raise RemoteError("invalid_release", "The independent updater does not match the selected release")
    _progress(home, record, "preparing")
    await dist._health(candidate, manifest)
    installation = {**plan["installation"], "claude_dir": plan["claude_dir"]}
    prepared = await source_updates.prepare_source(release, work / "source", installation)
    _progress(home, record, "preparing", source_prepared=prepared,
              updater_command=[str(candidate / manifest["executable"])])


async def _source_daemon(home, record, command, version):
    process = _spawn([*command, "--home", str(home), "server", "run"], home, record["id"],
                     log_name=f"daemon-{record['id']}.log", external=True, purpose="daemon")
    for _ in range(200):
        status = await _daemon(home)
        if status.get("running"):
            if status.get("version") != version:
                raise RemoteError("update_daemon_mismatch", "The uv manager has an unexpected version")
            return
        if process.poll() is not None:
            break
        await asyncio.sleep(0.1)
    raise RemoteError("update_restart_failed", "The uv manager did not start; inspect the update daemon log")


async def _source_verify(home, claude, prepared, version):
    return await _verify_cli(home, claude, prepared["cli_command"], version, env=external_environment())


async def _execute_source(home, record):
    from . import source_updates
    prepared, plan = record["source_prepared"], record["plan"]
    claude = Path(plan["claude_dir"]) if plan["claude_dir"] is not None else None
    installation = prepared["installation"]
    work = _directory(home) / f"work-{record['id']}"
    work.mkdir(exist_ok=True, mode=0o700)
    # Recovery can start with an incomplete uv environment. The verified frozen
    # updater remains executable and can test the same OS process-creation flags.
    check = await _preflight_process(home, record, command_prefix(), __version__)
    _progress(home, record, "preparing", process_preflight=[check])
    lock = FileLock(str(home / "runtime/startup.lock"), timeout=0)
    switch = home / "runtime/update-switch.json"
    try:
        lock.acquire()
    except Timeout:
        raise RemoteError("update_blocked", "A daemon startup is in progress; the uv environment was not changed") from None
    was_running, attempted, clear_gate = False, False, False
    snapshot = None
    try:
        blockers = _blockers(installation)
        if blockers:
            raise RemoteError("update_blocked", "Resolve local activity before replacing the uv environment", {"blockers": blockers})
        status = await _daemon(home)
        from .config import ensure_config_compatible
        ensure_config_compatible(home, plan["target_version"])
        was_running = bool(status.get("running") or status.get("unreachable")) or plan.get("restore_daemon", False)
        _progress(home, record, "quiescing", daemon_was_running=was_running)
        dist._json(switch, {"id": record["id"], "created_at": time.time()})
        await _stop_for_update(home, record)
        snapshot = await asyncio.to_thread(_database_snapshot, home, work)
        _progress(home, record, "activating", backup=snapshot)
        attempted = True
        try:
            result = await (source_updates.rollback_source(prepared, home, claude) if plan["action"] in {"rollback", "recover"}
                            else source_updates.activate_source(prepared, home, claude))
        except RemoteError as exc:
            attempted = exc.details.get("source_mutation_attempted", True)
            raise
        _progress(home, record, "verifying", activation=result)
        if was_running:
            await _source_daemon(home, record, prepared["cli_command"], plan["target_version"])
        doctor = await _source_verify(home, claude, prepared, plan["target_version"])
        await asyncio.to_thread(_verify_update_jobs, home, record, work, snapshot)
        await _release_manager(home)
        clear_gate = True
        dist._json(_directory(home) / "source-install.json", {
            "version": plan["target_version"], "previous_version": plan["current_version"] if plan["action"] == "update" else None,
            "prefix": installation["prefix"], "source": prepared["source"] if plan["action"] == "update" else {
                "repository": prepared["source"]["repository"], "version": plan["target_version"], "kind": "local_snapshot"},
            "source_record": str(Path(prepared["work"]) / "source-prepared.json"),
            "updater_command": record["updater_command"]})
        bindings = await asyncio.to_thread(_refresh_agent_skills, home, plan["target_version"], prepared["cli_command"])
        _progress(home, record, "rolled_back" if plan["action"] == "rollback" else "succeeded",
                  version=plan["target_version"], daemon_restarted=was_running, doctor=doctor,
                  agent_connections=bindings, retained_job_references=snapshot["job_reference_count"],
                  advice="Open a new Agent conversation to load updated Skills. Keep querying the original remote job IDs.")
    except BaseException as exc:
        external_change = isinstance(exc, RemoteError) and exc.code == "source_installation_changed"
        if external_change:
            record["recovery"] = {"state": "needs_attention", "advice": "Another installer changed the uv environment. It was not overwritten; inspect its version before restarting."}
        elif attempted or was_running:
            _progress(home, record, "recovering")
            try:
                await _stop_for_update(home, record)
                if attempted:
                    # The exact old environment is cached, including dependencies.
                    result = await source_updates.rollback_source(prepared, home, claude)
                    recovered_version = result["version"]
                else:
                    recovered_version = plan["current_version"]
                if was_running:
                    await _source_daemon(home, record, prepared["cli_command"], recovered_version)
                await _source_verify(home, claude, prepared, recovered_version)
                await asyncio.to_thread(_verify_update_jobs, home, record, work, snapshot)
                await _release_manager(home)
                clear_gate = True
                record["recovery"] = {"state": "restored", "version": recovered_version, "database_restored": False}
            except BaseException:
                record["recovery"] = {"state": "needs_attention", "advice": "The cached uv environment and Skill snapshot remain available; inspect this update before explicitly restoring them."}
        else:
            clear_gate = True
        raise
    finally:
        try:
            if clear_gate and switch.exists() and _read(switch).get("id") == record["id"]:
                switch.unlink()
        finally:
            lock.release()

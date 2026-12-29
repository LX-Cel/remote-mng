"""One local installation operation, shared by both downloadable launchers.

The launchers only select, download and verify a release. This module owns
activity checks, persistent recovery materials, activation and Skill binding.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
import re
import shutil
import time
import uuid

from filelock import FileLock, Timeout

from . import __version__, agent_integrations
from .identity import COMMAND_NAME, INSTALL_NAME
from . import distribution as dist, skill_install, updates
from .errors import RemoteError
from .install_files import INSTALL_MARKER, bound_shell_launcher
from .release_assets import standalone_archive_name


def _context(home, install_dir, claude_dir):
    if install_dir is None:
        # The installed Skill is an owned locator, including custom directories.
        skill = skill_install.skill_status(claude_dir)
        if skill.get("integrity") == "verified" and skill.get("binding_kind") == "stable":
            launcher = bound_shell_launcher(skill.get("bound_command"))
            if launcher is not None:
                candidate = launcher.parent.parent
                if dist.installation_status(candidate).get("installed"):
                    install_dir = candidate
        elif (claude_dir is None and skill.get("integrity") == "verified"
              and (skill.get("bound_command") or [None])[1:] == ["-P", "-m", "remote_mng"]):
            # Preserve the old online uv migration path when a verified Skill
            # establishes its ownership. A fresh install has no selected host.
            claude_dir = skill["claude_dir"]
    # This operation explicitly installs a standalone package when no existing
    # owned binding was found. A source CLI's ordinary update/status commands
    # instead stay with their own Python environment.
    return updates._context(home, install_dir, claude_dir, installing=True)


def _response(result, root, version, action, claude):
    state = result.get("state", "succeeded")
    command = None
    if state == "succeeded" and (Path(root) / INSTALL_MARKER).is_file():
        from .command_install import install_command
        command = install_command(root)
    skill = result.get("skill") or dist.legacy_skill_status(claude)
    connections = result.get("agent_connections") or []
    steps = [f"Open a new terminal and run: {COMMAND_NAME} ui (or {INSTALL_NAME} ui)."]
    if any(item.get("state") == "configured" for item in connections):
        steps.append("Open a new Agent conversation to load the installed Skill.")
    elif skill.get("integrity") == "verified" and skill.get("package_version") == version:
        steps.append("Open a new Claude Code session to load its updated Skill.")
    else:
        steps.append(f"The project Skill is separate. If missing, run '{COMMAND_NAME} skill install --project .' in the project root.")
        steps.append(f"Upgrades maintain existing managed Skills. Manage personal connections with '{COMMAND_NAME} ui --agents'.")
    if command and command["state"] != "ready":
        steps.insert(0, "CLI PATH setup needs attention; open the console with: " + command["fallback"])
    return {**result, "state": state, "action": action, "version": version, "skill": skill,
            "install_dir": str(root), "message": (result.get("message") or f"{INSTALL_NAME} is ready. Open a new terminal and run: {COMMAND_NAME} ui."
                if state == "succeeded" else result.get("error", {}).get("message", "Resolve the reported installation blocker and run this installer again.")),
            "command_integration": command, "next_steps": steps,
            "advice": steps[0] if command else result.get("advice", steps[-1])}


def _agent_selection(names, paths, home, root):
    if len(names) + len(paths) > 20 or any(name not in agent_integrations.HOSTS for name in names):
        raise RemoteError("invalid_arguments", "Choose known Agent names and at most 20 Skill destinations")
    selected = [(name, None) for name in dict.fromkeys(names)]
    for path in dict.fromkeys(agent_integrations.validate_skill_dir(value, home=home, install_dir=root) for value in paths):
        selected.append(("custom", path))
    return selected


def _configure_agents(selected, home, root, claude, version, *, source_command=None):
    outcomes = []
    for host, path in selected:
        try:
            if source_command:
                arguments = [*source_command, "--json", "--home", str(home), "agent", "connect", host]
                if path is not None:
                    arguments.extend(("--skill-dir", str(path)))
                if claude is not None:
                    arguments.extend(("--claude-dir", str(claude)))
                result = dist._process(arguments, cwd=home)
            elif version != __version__:
                raise RemoteError("agent_runtime_version_changed",
                                  "Open Agent settings using the retained version to configure its Skill")
            else:
                result = agent_integrations.connect(home, host, install_dir=root, claude_dir=claude, skill_dir=path)
        except (RemoteError, OSError) as exc:
            error = exc.as_dict() if isinstance(exc, RemoteError) else {
                "code": "agent_installation_failed", "message": str(exc)}
            result = {"id": host, "label": agent_integrations.HOSTS.get(host, "Custom Skill directory"),
                      "state": "needs_attention", "error": error,
                      "skill_dir": str(path / INSTALL_NAME) if path is not None else None}
        outcomes.append(result)
    return outcomes


async def _finish(home, root, claude, record, version, no_start):
    status = await updates._daemon(home)
    if status.get("unreachable") or (status.get("running") and status.get("version") != version):
        plan = {"id": record["id"], "action": "update", "state": "ready", "created_at": time.time(),
                "current_version": status.get("version") or version, "target_version": version,
                "home": str(home), "install_dir": str(root), "claude_dir": str(claude) if claude is not None else None,
                "installation": updates._installation(root)}
        record.update(updates.foreground_record(record["id"], plan))
        executable = dist._manifest(root / "versions" / version)["executable"]
        await updates._preflight_process(home, record, [str(root / "versions" / version / executable)], version)
        switch = home / "runtime/update-switch.json"
        with FileLock(str(home / "runtime/startup.lock"), timeout=0):
            dist._json(switch, {"id": record["id"], "created_at": time.time()})
            try:
                updates._progress(home, record, "quiescing", daemon_was_running=True)
                await updates._stop_for_update(home, record)
                await updates._start_daemon(home, root, record, version)
                doctor = await updates._verify_live(home, root, claude, version, True)
                await updates._release_manager(home)
                updates._progress(home, record, "succeeded", doctor=doctor, daemon_restarted=True, version=version)
                return doctor
            except Exception as exc:
                error = exc.as_dict() if isinstance(exc, RemoteError) else {
                    "code": "installation_restart_failed", "message": "The installed manager could not restart"}
                updates._progress(home, record, "failed", error=error)
                raise
            finally:
                if switch.exists() and updates._read(switch).get("id") == record["id"]:
                    switch.unlink()
    if not no_start and not status.get("running"):
        await updates._start_daemon(home, root, record, version)
    doctor = await updates._verify_live(home, root, claude, version, not no_start or bool(status.get("running")))
    await updates._release_manager(home)
    return doctor


async def install(archive, sha256, *, home=None, install_dir=None, claude_dir=None,
                  repository, tag, preview=False, no_start=False, offline=False, agents=(), skill_dirs=()):
    """Install or update the selected verified package without manual sequencing."""
    from .identity import DISTRIBUTION
    if DISTRIBUTION:
        repository = "distribution/" + DISTRIBUTION["id"]
        offline = DISTRIBUTION["source"] == "offline"
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository or "") or not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag or ""):
        raise RemoteError("invalid_release_source", "Select an exact release from a GitHub owner/repository")
    if not isinstance(sha256, str) or not dist._HASH.fullmatch(sha256):
        raise RemoteError("invalid_checksum", "The installer needs the selected release's complete SHA256")
    home, root, claude = _context(home, install_dir, claude_dir)
    selected = _agent_selection(agents, skill_dirs, home, root)

    async def respond(result, reported_root, version, action, *, source_command=None):
        if selected and result.get("state", "succeeded") == "succeeded":
            connected = await asyncio.to_thread(
                _configure_agents, selected, home, reported_root, claude, version, source_command=source_command,
            )
            entries = {(row.get("id"), row.get("skill_dir")): row for row in (*result.get("agent_connections", []), *connected)}
            result = {**result, "agent_connections": list(entries.values())}
        return _response(result, reported_root, version, action, claude)

    directory = updates._directory(home, create=True)
    if (home / "runtime/update-switch.json").exists():
        raise RemoteError("update_recovery_required", "A previous update needs recovery before installation can continue.",
                          {"advice": "Ask your Agent to inspect remote-mng update status and recover the existing update."})
    skill = dist.legacy_skill_status(claude)
    # One owner for the whole synchronous operation, not just its final switch.
    lock = FileLock(str(directory / "schedule.lock"), timeout=0)
    try:
        lock.acquire()
    except Timeout:
        raise RemoteError("update_busy", "Another installation or update is already running") from None
    work = None
    try:
        for path in directory.glob("update-*.json"):
            active = updates._record_status(home, path.stem.removeprefix("update-"))
            if active["state"] not in updates.TERMINAL:
                raise RemoteError("update_busy", "An existing update is still running; inspect it before starting another.", {"id": active["id"]})
        update_id = uuid.uuid4().hex
        archive = Path(archive).expanduser().absolute()
        if await asyncio.to_thread(dist._digest, archive) != sha256.lower():
            raise RemoteError("artifact_checksum_mismatch", "Package checksum mismatch; the existing installation was retained")
        stage = directory / f"work-{update_id}"
        dist._safe_path(stage)
        stage.mkdir(mode=0o700)
        work = stage
        cached = work / f"remote-mng-{tag[1:]}.zip"
        await asyncio.to_thread(shutil.copyfile, archive, cached)
        candidate = work / "updater"
        candidate.mkdir(mode=0o700)
        manifest = await asyncio.to_thread(dist._extract, cached, sha256, candidate)
        from .identity import ensure_same, profile_of
        ensure_same(DISTRIBUTION, profile_of(manifest))
        version = manifest["version"]
        if tag != "v" + version:
            raise RemoteError("invalid_release_source", "The package version differs from the selected release")
        source = {"repository": repository, "tag": tag,
                  "asset": standalone_archive_name(version, manifest["platform"]), "sha256": sha256.lower()}
        release = {**source, "version": version, "platform": manifest["platform"], "prerelease": bool(preview)}
        installed = dist.installation_status(root)
        daemon = await updates._daemon(home)
        binding = skill.get("bound_command") or []
        source_binding = (not installed.get("installed") and skill.get("integrity") == "verified" and
                          len(binding) == 4 and binding[1:] == ["-P", "-m", "remote_mng"])
        if source_binding:
            if offline or DISTRIBUTION:
                raise RemoteError("offline_source_installation_unsupported",
                                  "This offline package cannot replace an existing Python/uv installation. Its program, Skill and manager were preserved; use a supported standalone installation for offline updates.",
                                  {"source_mutation_attempted": False, "installation_changed": False,
                                   "network_checked": False})
            from .bootstrap_source import prepare_existing_uv
            from .releases import get_release
            release = await asyncio.to_thread(get_release, repository, tag, channel="preview" if preview else "stable")
            if release["sha256"] != sha256.lower():
                raise RemoteError("invalid_release_source", "The selected package differs from the published release")
            prepared = await prepare_existing_uv(skill["bound_command"], release, work / "source", home, claude)
            installation = {**prepared["installation"], "current_version": prepared["installation"]["version"],
                            "installed": True, "repository": repository}
        elif installed.get("installed"):
            installation = updates._installation(root)
            prepared = None
        else:
            if daemon.get("running") or daemon.get("unreachable"):
                raise RemoteError("update_blocked", "An existing manager uses this state directory; preserve its installation before continuing.")
            if skill.get("integrity") == "verified":
                raise RemoteError("installation_conflict", "A different installation owns this Skill; use its installer or Agent update entry.")
            record = {"id": update_id}
            if not no_start:
                await updates._preflight_process(home, record, [str(candidate / manifest["executable"])], version)
            result = await dist.install_artifact(cached, sha256, install_dir=root, home=home, claude_dir=claude, source=source)
            if offline:
                # Even a later startup blocker leaves a real offline program
                # installed; its Agent must not fall back to online discovery.
                updates.save_delivery(home, "offline")
            try:
                doctor = await _finish(home, root, claude, record, version, no_start)
            except RemoteError as exc:
                return await respond({"state": "blocked", "error": exc.as_dict(), "installed": True}, root, version, "installed")
            updates.save_channel(home, "preview" if preview else "stable")
            updates.save_delivery(home, "offline" if offline else "online")
            return await respond({**result, "doctor": doctor, "channel": "preview" if preview else "stable",
                                  "delivery": "offline" if offline else "online"}, root, version, "installed")
        blockers = updates._blockers(installation)
        if blockers:
            raise RemoteError("update_blocked", "The selected installation could not be prepared for replacement.", {"blockers": blockers})
        # Source updates retain their uv prefix; root is only the standalone
        # coordination context and must not be reported as the program location.
        reported_root = Path(installation["prefix"]) if source_binding else root
        source_command = prepared["cli_command"] if source_binding else None
        current_version = installation["current_version"]
        if tuple(map(int, current_version.split("."))) > tuple(map(int, version.split("."))):
            updates.save_delivery(home, "offline" if offline else "online")
            return await respond({"state": "succeeded", "changed": False,
                                  "message": "A newer version is already installed; it was retained."},
                                 reported_root, current_version, "unchanged", source_command=source_command)
        if current_version == version:
            if source_binding:
                # The helper already verified the original source files/Skill.
                if not no_start and not daemon.get("running"):
                    await updates._source_daemon(home, {"id": update_id}, prepared["cli_command"], version)
            else:
                try:
                    await dist.prepare_artifact(cached, sha256, install_dir=root, home=home, claude_dir=claude, source=source)
                except RemoteError as exc:
                    if exc.code != "release_integrity_failed":
                        raise
                    from .install_repair import repair
                    result = await repair(home, root, claude, candidate, manifest, source, update_id,
                                          no_start=no_start, offline=offline)
                    return await respond(result, reported_root, version, "repaired")
                await _finish(home, root, claude, {"id": update_id}, version, no_start)
            updates.save_channel(home, "preview" if preview else "stable")
            updates.save_delivery(home, "offline" if offline else "online")
            return await respond({"state": "succeeded", "changed": False, "delivery": "offline" if offline else "online"},
                                 reported_root, version, "unchanged", source_command=source_command)
        plan = {"id": uuid.uuid4().hex, "action": "update", "state": "ready", "created_at": time.time(),
                "current_version": current_version, "target_version": version,
                "home": str(home), "install_dir": str(root), "claude_dir": str(claude) if claude is not None else None,
                "installation": installation, "release": release,
                "restore_daemon": not no_start, "channel": "preview" if preview else "stable",
                "offline": bool(offline), "delivery": "offline" if offline else "online"}
        record = updates.foreground_record(update_id, plan,
                    updater_command=[str(candidate / manifest["executable"])], offline=bool(offline))
        if prepared is not None:
            record["source_prepared"] = prepared
        else:
            # _execute consumes the already-verified local archive, without a
            # second network request or version selection.
            target = work / release["asset"]
            if target != cached:
                await asyncio.to_thread(shutil.copyfile, cached, target)
        updates.write_receipt(directory / f"update-{update_id}.json", record)
        # The installer is already a dedicated foreground operation. Keep the
        # journal/recovery semantics without creating another worker process.
        result = await updates.run_worker(home, update_id, monitor_lifetime=0)
        actual_version = version
        if result["state"] != "succeeded":
            actual_version = result.get("recovery", {}).get("version")
            if not source_binding:
                try:
                    actual_version = dist.installation_status(root).get("current_version")
                except RemoteError:
                    actual_version = None
        return await respond(result, reported_root, actual_version, "updated", source_command=source_command)
    finally:
        try:
            # Only a published journal can depend on this call's private staging
            # directory. Failed preflight and unchanged installs never publish one.
            if work is not None and not (directory / f"update-{update_id}.json").exists():
                dist._safe_path(work)
                await asyncio.to_thread(shutil.rmtree, work)
        finally:
            lock.release()

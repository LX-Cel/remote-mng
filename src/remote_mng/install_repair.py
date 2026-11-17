"""Repair a damaged installed version from its already verified exact package."""
from __future__ import annotations

import asyncio
import shutil
import time

from filelock import FileLock

from . import distribution as dist, skill_install, updates
from .errors import RemoteError


async def repair(home, root, claude, candidate, manifest, source, update_id, *, no_start, offline):
    version = manifest["version"]
    final = root / "versions" / version
    original = dist._manifest(final)
    if original != manifest:
        raise RemoteError("release_conflict", "Repair requires the exact package originally installed for this version")
    stage, backup = root / f".stage-repair-{update_id}", root / f".repair-backup-{update_id}"
    for path in (stage, backup, final):
        dist._safe_path(path)
        if not path.is_relative_to(root):
            raise RemoteError("unsafe_install_path", "Repair paths must belong to the selected installation")
    # Validate an executable copy on the installation volume before taking down
    # the manager. The retained damaged directory supplies exact failure recovery.
    await asyncio.to_thread(shutil.copytree, candidate, stage)
    record = None
    try:
        health = await dist._health(stage, manifest)
        plan = {"id": update_id, "action": "update", "state": "ready", "created_at": time.time(),
                           "current_version": version, "target_version": version,
                           "home": str(home), "install_dir": str(root), "claude_dir": str(claude),
                           "installation": updates._installation(root)}
        record = updates.foreground_record(update_id, plan, repair=True, offline=offline, repair_backup=str(backup))
        updates._progress(home, record, "preparing")
        switch = home / "runtime/update-switch.json"
        status = await updates._daemon(home)
        restart = bool(status.get("running") or status.get("unreachable") or not no_start)
        if restart:
            await updates._preflight_process(home, record, [str(stage / manifest["executable"])], version)
        skill_root, skills, skill_dir = skill_install._paths(claude)
        prior_skill, prior_manifest = skill_install._inspect(skill_root, skills, skill_dir)
        if prior_skill["installed"]:
            skill_install._require_owned(prior_skill)
        saved_skill = skill_install._snapshot(skill_dir, prior_manifest) if prior_manifest else None
        candidate_skill = None
        replaced, quiesced, clear_gate = False, False, False
        snapshot = None
        work = updates._directory(home) / f"work-{update_id}"
        with FileLock(str(home / "runtime/startup.lock"), timeout=0):
            with dist._prepare(root):
                if dist.installation_status(root)["current_version"] != version or dist._manifest(final) != original:
                    raise RemoteError("installation_changed", "The selected version changed during repair preparation")
                dist._json(switch, {"id": update_id, "created_at": time.time()})
                try:
                    updates._progress(home, record, "quiescing", daemon_was_running=restart)
                    await updates._stop_for_update(home, record)
                    quiesced = True
                    snapshot = await asyncio.to_thread(updates._database_snapshot, home, work)
                    updates._progress(home, record, "activating", backup=snapshot)
                    final.rename(backup)
                    try:
                        stage.rename(final)
                    except BaseException:
                        backup.rename(final)
                        raise
                    replaced = True
                    prepared = dist._save_prepared(root, final, manifest, health, source)
                    await dist._activate_prepared_locked(root, prepared, home, claude)
                    candidate_skill = skill_install._inspect(skill_root, skills, skill_dir)[1]
                    updates._progress(home, record, "verifying")
                    if restart:
                        await updates._start_daemon(home, root, record, version)
                    doctor = await updates._verify_live(home, root, claude, version, restart)
                    await asyncio.to_thread(updates._verify_update_jobs, home, record, work, snapshot)
                    await updates._release_manager(home)
                    clear_gate = True
                    updates._progress(home, record, "succeeded", version=version, changed=True,
                                      doctor=doctor, daemon_restarted=restart)
                except Exception as exc:
                    if quiesced:
                        updates._progress(home, record, "recovering")
                        try:
                            if replaced or backup.exists():
                                await updates._stop_for_update(home, record)
                                if final.exists():
                                    failed = root / f".repair-failed-{update_id}"
                                    dist._safe_path(failed)
                                    final.rename(failed)
                                backup.rename(final)
                            with skill_install._prepare_lock(skills):
                                current, current_manifest = skill_install._inspect(skill_root, skills, skill_dir)
                                if current_manifest != prior_manifest:
                                    if current_manifest != candidate_skill:
                                        raise RemoteError("skill_conflict", "The managed Skill changed during repair recovery")
                                    skill_install._require_owned(current)
                                    skill_install._remove_verified(skill_dir, skills)
                                    if saved_skill is not None:
                                        skill_install._write_files(skill_dir, saved_skill, skills)
                            if restart and not (await updates._daemon(home)).get("running"):
                                await updates._start_daemon(home, root, record, version)
                            await updates._verify_live(home, root, claude, version, restart)
                            await asyncio.to_thread(updates._verify_update_jobs, home, record, work, snapshot)
                            await updates._release_manager(home)
                            record["recovery"] = {"state": "restored", "version": version,
                                                  "original_damage_retained": True, "database_restored": False}
                            clear_gate = True
                        except Exception:
                            record["recovery"] = {"state": "needs_attention", "version": version}
                            # Keep the stable version path recoverable even if
                            # restoring the damaged original cannot complete.
                            # Recovery can then validate and activate this exact
                            # candidate through the ordinary update recover path.
                            try:
                                dist._verify(final, manifest)
                            except (OSError, RemoteError):
                                try:
                                    rescue = root / f".stage-repair-rescue-{update_id}"
                                    dist._safe_path(rescue)
                                    await asyncio.to_thread(shutil.copytree, candidate, rescue)
                                    dist._verify(rescue, manifest)
                                    await updates._stop_for_update(home, record)
                                    if final.exists():
                                        retained = backup if not backup.exists() else root / f".repair-unrecovered-{update_id}"
                                        dist._safe_path(retained)
                                        final.rename(retained)
                                    rescue.rename(final)
                                    record["recovery"]["verified_candidate_retained"] = True
                                except Exception:
                                    record["recovery"]["verified_candidate_retained"] = False
                    else:
                        # No program switch occurred. A failed close must still
                        # verify the original manager before admitting new work.
                        clear_gate = not restart or bool((await updates._daemon(home)).get("running"))
                    error = exc.as_dict() if isinstance(exc, RemoteError) else {
                        "code": "installation_repair_failed", "message": "The selected installation could not be repaired"}
                    updates._progress(home, record, "failed", error=error)
                finally:
                    if clear_gate and switch.exists() and updates._read(switch).get("id") == update_id:
                        switch.unlink()
        return record
    except Exception as exc:
        if record is not None and record["state"] not in updates.TERMINAL:
            error = exc.as_dict() if isinstance(exc, RemoteError) else {
                "code": "installation_repair_failed", "message": "Repair preparation could not complete"}
            updates._progress(home, record, "failed", error=error)
        raise
    finally:
        if stage.exists():
            dist._remove_stage(stage, root)

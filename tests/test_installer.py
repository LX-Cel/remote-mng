"""One-operation install journeys with real archives, records and Skill binding.

Only candidate executables and OS process lifetime are simulated. Artifact
verification, installation activation, durable update journals and rollback are
the production implementations, isolated below pytest's temporary directory.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
from pathlib import Path
import sqlite3
import stat
import time
from unittest.mock import AsyncMock
import zipfile

import pytest
from filelock import FileLock

from remote_mng import cli, distribution as dist, installer, runtime, skill_install, updates
from remote_mng.errors import RemoteError


def artifact(tmp_path, version="0.5.0"):
    platform = runtime.platform_tag()
    executable = "rmg.exe" if platform.startswith("windows-") else "rmg"
    payloads = {executable: b"isolated candidate " + version.encode(), "_internal/resource.txt": b"fixture"}
    manifest = {"format": 1, "product": "remote-mng", "version": version, "platform": platform,
                "executable": executable, "contracts": dict(runtime.CONTRACTS),
                "files": {name: hashlib.sha256(data).hexdigest() for name, data in payloads.items()}}
    archive = tmp_path / f"selected-{version}.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        for name, data in payloads.items():
            entry = zipfile.ZipInfo(name)
            entry.external_attr = (stat.S_IFREG | 0o755) << 16
            bundle.writestr(entry, data)
        bundle.writestr(zipfile.ZipInfo(dist.MANIFEST), json.dumps(manifest))
    return archive, hashlib.sha256(archive.read_bytes()).hexdigest()


@pytest.fixture
def environment(tmp_path, monkeypatch):
    personal = tmp_path / "isolated user"
    personal.mkdir()
    monkeypatch.setenv("HOME", str(personal))
    monkeypatch.setenv("USERPROFILE", str(personal))
    monkeypatch.setenv("LOCALAPPDATA", str(personal / "Local"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(personal / ".config"))
    monkeypatch.delenv("ZDOTDIR", raising=False)
    selected = {"home": tmp_path / "state's 中文", "install_dir": tmp_path / "installation's 中文",
                "claude_dir": tmp_path / "Claude's 中文"}
    monkeypatch.setenv("RMG_HOME", str(selected["home"]))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(selected["claude_dir"]))
    state = {"daemon": {"running": False, "version": None}, "calls": [], "health_fail": set(),
             "preflight_fail": set(), "verify_fail": set(), "paths": selected}

    async def health(directory, manifest):
        state["calls"].append(("health", manifest["version"]))
        if manifest["version"] in state["health_fail"]:
            raise RemoteError("candidate_health_failed", "The candidate did not pass its checks")
        return {"runtime": "passed", "daemon": "passed"}

    def process(command, **kwargs):
        assert "setup" in command, command
        manifest = dist._manifest(Path(command[0]).parent)
        selected_claude = command[command.index("--claude-dir") + 1]
        binding = json.loads(command[command.index("--bind-command-json") + 1])
        with monkeypatch.context() as candidate_version:
            candidate_version.setattr(skill_install, "__version__", manifest["version"])
            skill = skill_install.install_skill(selected_claude, binding=binding)
        state["calls"].append(("setup", manifest["version"]))
        return {"state": "ready", "skill": skill}

    async def daemon(home):
        assert Path(home) == selected["home"]
        return copy.deepcopy(state["daemon"])

    async def preflight(home, record, command, version):
        state["calls"].append(("preflight", version))
        if version in state["preflight_fail"]:
            raise RemoteError("update_process_restricted", "Independent manager startup is restricted")
        assert Path(command[0]).is_file()
        return {"state": "passed", "version": version}

    async def start(home, root, record, version):
        assert Path(root) == selected["install_dir"]
        state["calls"].append(("start", version))
        state["daemon"] = {"running": True, "version": version, "update": {"ready": True, "blockers": []}}
        return copy.deepcopy(state["daemon"])

    async def stop(home, record):
        state["calls"].append(("stop", state["daemon"].get("version")))
        old = state["daemon"].get("running", False)
        state["daemon"] = {"running": False, "version": None}
        return old

    async def verify(home, root, claude, version, restart):
        state["calls"].append(("verify", version))
        if version in state["verify_fail"]:
            raise RemoteError("update_verification_failed", "Final doctor failed")
        assert dist.installation_status(root)["current_version"] == version
        skill = dist.legacy_skill_status(claude)
        assert skill["integrity"] in {"verified", "modified", "not_selected"}
        if skill["integrity"] == "verified" and not skill.get("agent"):
            assert skill["package_version"] == version
        if restart:
            assert state["daemon"]["running"] and state["daemon"]["version"] == version
        return {"state": "ready", "version": version}

    def no_download(*args, **kwargs):
        raise AssertionError("Bootstrap must consume its selected local archive, not download again")

    monkeypatch.setattr(dist, "_health", health)
    monkeypatch.setattr(dist, "_process", process)
    monkeypatch.setattr(dist, "download_release", no_download)
    monkeypatch.setattr(updates, "_daemon", daemon)
    monkeypatch.setattr(updates, "_preflight_process", preflight)
    monkeypatch.setattr(updates, "_start_daemon", start)
    monkeypatch.setattr(updates, "_stop_for_update", stop)
    monkeypatch.setattr(updates, "_verify_live", verify)
    monkeypatch.setattr(updates, "_release_manager", AsyncMock())
    return state


async def install_version(tmp_path, environment, version="0.5.0", **kwargs):
    archive, digest = artifact(tmp_path, version)
    paths = environment["paths"]
    return await installer.install(archive, digest, **paths, repository="LX-Cel/remote-mng", tag="v" + version, **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize("preview,no_start", [(False, False), (True, False), (False, True)])
async def test_fresh_install_verifies_binds_skill_and_reports_real_success(tmp_path, environment, preview, no_start):
    result = await install_version(tmp_path, environment, preview=preview, no_start=no_start)
    paths = environment["paths"]
    assert result["state"] == "succeeded" and result["action"] == "installed"
    assert result["install_dir"] == str(paths["install_dir"])
    assert result["version"] == "0.5.0" and result["doctor"]["state"] == "ready"
    assert result["channel"] == ("preview" if preview else "stable")
    assert updates.update_channel(paths["home"]) == result["channel"]
    assert skill_install.skill_status(paths["claude_dir"])["binding_kind"] == "stable"
    assert environment["daemon"]["running"] is (not no_start)
    assert any(call[0] == "preflight" for call in environment["calls"]) is (not no_start)


@pytest.mark.asyncio
async def test_installer_defaults_to_core_and_keeps_null_update_receipt(tmp_path, environment):
    paths = dict(environment["paths"])
    claude = paths.pop("claude_dir")
    for version in ("0.5.0", "0.6.0"):
        archive, digest = artifact(tmp_path, version)
        result = await installer.install(archive, digest, **paths, repository="LX-Cel/remote-mng", tag="v" + version)
        assert result["state"] == "succeeded"
        assert result["skill"]["integrity"] == "not_selected"
        assert any("rmg skill install --project ." in step for step in result["next_steps"])
    assert result["plan"]["claude_dir"] is None
    assert not claude.exists()
    assert not any(action == "setup" for action, _ in environment["calls"])


def test_setup_needs_explicit_personal_skill_opt_in_even_in_a_claude_environment(tmp_path, monkeypatch, capsys):
    home, ambient = tmp_path / "state", tmp_path / "configured profile"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(ambient))
    monkeypatch.setenv("RMG_HOME", str(home))
    monkeypatch.setenv("RMG_INSTALL_ROOT", str(tmp_path / "program"))

    def setup(*options):
        assert cli.main(["--json", "--home", str(home), "setup", *options]) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["state"] == "ready"
        return result["skill"]

    assert setup()["integrity"] == "not_selected"
    assert not ambient.exists() and not (tmp_path / ".claude").exists()
    assert setup("--claude-dir", str(ambient))["integrity"] == "verified"
    skill = ambient / "skills/remote-mng/SKILL.md"
    skill.write_text("personal edits", encoding="utf-8")
    assert setup()["integrity"] == "not_selected"
    assert skill.read_text(encoding="utf-8") == "personal edits"


@pytest.mark.asyncio
async def test_repeat_installs_leave_no_unreferenced_staging_with_or_without_skill_conflict(tmp_path, environment):
    await install_version(tmp_path, environment)
    updates_dir = updates._directory(environment["paths"]["home"])
    for _ in range(10):
        result = await install_version(tmp_path, environment)
        assert result["action"] == "unchanged"
    (environment["paths"]["claude_dir"] / "skills/remote-mng/SKILL.md").write_text("Personal instructions")
    for _ in range(10):
        result = await install_version(tmp_path, environment)
        assert result["action"] == "unchanged"
        assert result["skill"]["integrity"] == "modified"
    assert list(updates_dir.glob("work-*")) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["checksum", "tag", "invalid_repository", "bad_checksum"])
async def test_invalid_selected_artifact_never_activates_or_stops_existing_manager(tmp_path, environment, failure):
    await install_version(tmp_path, environment)
    baseline = list(environment["calls"])
    archive, digest = artifact(tmp_path, "0.6.0")
    options = {"repository": "LX-Cel/remote-mng", "tag": "v0.6.0"}
    if failure == "checksum":
        digest = "0" * 64
    elif failure == "tag":
        options["tag"] = "v0.7.0"
    elif failure == "invalid_repository":
        options["repository"] = "https://evil.invalid/repo"
    else:
        digest = "not-a-digest"
    with pytest.raises(RemoteError):
        await installer.install(archive, digest, **environment["paths"], **options)
    assert environment["calls"] == baseline
    assert dist.installation_status(environment["paths"]["install_dir"])["current_version"] == "0.5.0"
    assert environment["daemon"]["running"] and environment["daemon"]["version"] == "0.5.0"


@pytest.mark.asyncio
async def test_optional_skill_conflict_preserves_user_edit_during_upgrade(tmp_path, environment):
    await install_version(tmp_path, environment)
    paths = environment["paths"]
    skill = paths["claude_dir"] / "skills/remote-mng/SKILL.md"
    skill.write_text("Personal changes: preserve me", encoding="utf-8")
    upgraded = await install_version(tmp_path, environment, "0.6.0")
    assert upgraded["state"] == "succeeded" and upgraded["skill"]["integrity"] == "modified"
    assert ("setup", "0.6.0") not in environment["calls"]
    assert skill.read_text(encoding="utf-8") == "Personal changes: preserve me"
    assert dist.installation_status(paths["install_dir"])["current_version"] == "0.6.0"


@pytest.mark.asyncio
async def test_repeat_same_version_preserves_user_state_and_does_not_restart_manager(tmp_path, environment):
    await install_version(tmp_path, environment)
    environment["daemon"]["update"] = {"ready": False, "blockers": [{"code": "active_sessions", "count": 2}]}
    paths = environment["paths"]
    extension = paths["claude_dir"] / "remote-mng/USER.md"
    extension.parent.mkdir()
    extension.write_text("个人部署说明", encoding="utf-8")
    local_state = paths["home"] / "user-state.json"
    local_state.write_text('{"original_job_id":"keep-123"}', encoding="utf-8")
    before = {path: path.read_bytes() for path in (extension, local_state, paths["install_dir"] / "current-version")}
    old_starts = [call for call in environment["calls"] if call[0] in {"stop", "start", "setup"}]
    result = await install_version(tmp_path, environment)
    assert result["state"] == "succeeded" and result["action"] == "unchanged" and not result["changed"]
    assert before == {path: path.read_bytes() for path in before}
    assert [call for call in environment["calls"] if call[0] in {"stop", "start", "setup"}] == old_starts


@pytest.mark.asyncio
async def test_same_version_repair_closes_activity_after_candidate_is_validated(tmp_path, environment, monkeypatch):
    await install_version(tmp_path, environment)
    paths = environment["paths"]
    manifest = dist._manifest(paths["install_dir"] / "versions/0.5.0")
    executable = paths["install_dir"] / "versions/0.5.0" / manifest["executable"]
    executable.write_bytes(b"damaged executable")
    environment["daemon"]["update"] = {"ready": False, "blockers": [{"code": "active_sessions", "count": 2}]}
    original_stop = updates._stop_for_update
    async def observe_owner(home, record):
        assert updates._record_status(home, record["id"])["state"] == "quiescing"
        return await original_stop(home, record)
    monkeypatch.setattr(updates, "_stop_for_update", observe_owner)
    before = len(environment["calls"])
    result = await install_version(tmp_path, environment)
    assert result["state"] == "succeeded" and result["action"] == "repaired" and result["changed"]
    calls = environment["calls"][before:]
    assert calls.index(("health", "0.5.0")) < calls.index(("stop", "0.5.0"))
    assert ("start", "0.5.0") in calls
    dist._verify(executable.parent, manifest)
    backup = Path(result["repair_backup"])
    assert (backup / manifest["executable"]).read_bytes() == b"damaged executable"
    assert not (paths["home"] / "runtime/update-switch.json").exists()
    assert result["plan"]["id"] == result["id"]
    plan = dict(result["plan"], id="a" * 32, target_version="0.6.0")
    monkeypatch.setattr(updates, "check_update", AsyncMock(return_value=plan))
    def spawn(command, home, update_id):
        record = updates._record_status(home, update_id)
        updates._progress(home, record, "succeeded")
    monkeypatch.setattr(updates, "_spawn", spawn)
    following = await updates.start_update(**paths)
    assert following["state"] == "succeeded" and following["plan"]["id"] == plan["id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("unreachable", [False, True])
async def test_repeat_install_restarts_old_or_unreachable_manager_with_terminal_receipt(tmp_path, environment, monkeypatch, unreachable):
    await install_version(tmp_path, environment)
    paths = environment["paths"]
    environment["daemon"].update(running=not unreachable, unreachable=unreachable, version="0.4.0")
    original_stop = updates._stop_for_update
    async def observe_owner(home, record):
        observed = updates._record_status(home, record["id"])
        assert observed["state"] == "quiescing" and observed["plan"]["id"] == record["id"]
        assert observed["plan"]["home"] == str(paths["home"])
        assert observed["plan"]["claude_dir"] == str(paths["claude_dir"])
        return await original_stop(home, record)
    monkeypatch.setattr(updates, "_stop_for_update", observe_owner)
    assert (await install_version(tmp_path, environment))["state"] == "succeeded"
    records = list(updates._directory(paths["home"]).glob("update-*.json"))
    assert len(records) == 1
    record = updates._record_status(paths["home"], records[0].stem.removeprefix("update-"))
    assert record["state"] == "succeeded"
    assert (await install_version(tmp_path, environment))["action"] == "unchanged"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["snapshot", "verify", "restore_rename"])
async def test_same_version_repair_recovers_or_retains_gate_after_shutdown(tmp_path, environment, monkeypatch, failure):
    await install_version(tmp_path, environment)
    paths = environment["paths"]
    directory = paths["install_dir"] / "versions/0.5.0"
    manifest = dist._manifest(directory)
    (directory / "_internal/resource.txt").write_bytes(b"damaged optional resource")
    skill_dir = paths["claude_dir"] / "skills/remote-mng"
    original_skill = {p.relative_to(skill_dir): p.read_bytes() for p in skill_dir.rglob("*") if p.is_file()}
    if failure == "snapshot":
        monkeypatch.setattr(updates, "_database_snapshot", lambda *a: (_ for _ in ()).throw(OSError("snapshot failed")))
    else:
        original_verify = updates._verify_live
        calls = 0
        async def failed_once(*args):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RemoteError("update_verification_failed", "Injected final verification failure")
            return await original_verify(*args)
        monkeypatch.setattr(updates, "_verify_live", failed_once)
        if failure == "restore_rename":
            original_rename = Path.rename
            def rename(path, target):
                if path.name.startswith(".repair-backup-"):
                    raise OSError("Injected recovery rename failure")
                return original_rename(path, target)
            monkeypatch.setattr(Path, "rename", rename)
    result = await install_version(tmp_path, environment)
    assert result["state"] == "failed"
    gate = paths["home"] / "runtime/update-switch.json"
    if failure == "restore_rename":
        assert result["recovery"]["state"] == "needs_attention" and gate.exists()
        assert Path(result["repair_backup"]).exists()
        assert result["recovery"]["verified_candidate_retained"] is True
        dist._verify(directory, manifest)
        monkeypatch.setattr(Path, "rename", original_rename)
        workers = []
        def spawn(command, home, update_id):
            workers.append(asyncio.create_task(updates.run_worker(home, update_id, monitor_lifetime=0)))
        monkeypatch.setattr(updates, "_spawn", spawn)
        recovery = await updates.recover_update(**paths, update_id=result["id"])
        await asyncio.gather(*workers)
        recovered = updates._record_status(paths["home"], recovery["id"])
        assert recovered["state"] == "succeeded", recovered
        assert recovered["recovery_of"] == result["id"] and not gate.exists()
        assert environment["daemon"]["running"] and environment["daemon"]["version"] == "0.5.0"
        dist._verify(directory, manifest)
    else:
        assert result["recovery"]["state"] == "restored" and not gate.exists()
        assert environment["daemon"]["running"] and environment["daemon"]["version"] == "0.5.0"
        assert (directory / "_internal/resource.txt").read_bytes() == b"damaged optional resource"
        assert original_skill == {p.relative_to(skill_dir): p.read_bytes() for p in skill_dir.rglob("*") if p.is_file()}
    assert manifest["version"] == "0.5.0"


@pytest.mark.asyncio
async def test_default_rerun_discovers_custom_skill_binding_and_marker_context(tmp_path, environment, monkeypatch):
    await install_version(tmp_path, environment, no_start=True)
    paths = environment["paths"]
    monkeypatch.setenv("RMG_HOME", str(tmp_path / "unrelated-default-state"))
    actual = installer._context(None, None, None)
    assert actual == (paths["home"], paths["install_dir"], paths["claude_dir"])
    archive, digest = artifact(tmp_path)
    result = await installer.install(archive, digest, repository="LX-Cel/remote-mng", tag="v0.5.0", no_start=True)
    assert result["action"] == "unchanged" and result["install_dir"] == str(paths["install_dir"])
    assert not (tmp_path / "unrelated-default-state").exists()


@pytest.mark.asyncio
async def test_newer_installed_version_is_retained_without_stopping_or_switching(tmp_path, environment):
    await install_version(tmp_path, environment, "0.6.0")
    baseline = list(environment["calls"])
    result = await install_version(tmp_path, environment, "0.5.0")
    assert result["state"] == "succeeded" and result["action"] == "unchanged"
    assert result["version"] == "0.6.0" and result["changed"] is False
    assert environment["calls"] == baseline
    assert dist.installation_status(environment["paths"]["install_dir"])["current_version"] == "0.6.0"


def seed_durable_state(home):
    with sqlite3.connect(home / "state.sqlite3") as connection:
        connection.execute("CREATE TABLE records (id TEXT PRIMARY KEY, kind TEXT NOT NULL, data TEXT NOT NULL)")
        for item_id, kind, record in [("task-1", "task", {"id": "task-1", "title": "keep task"}),
                                     ("ref-1", "job_reference", {"id": "ref-1", "target": "board", "job_id": "remote-original"})]:
            connection.execute("INSERT INTO records VALUES (?, ?, ?)", (item_id, kind, json.dumps(record)))


@pytest.mark.asyncio
async def test_managed_upgrade_uses_cached_archive_and_persistent_worker_journal(tmp_path, environment):
    await install_version(tmp_path, environment)
    paths = environment["paths"]
    seed_durable_state(paths["home"])
    result = await install_version(tmp_path, environment, "0.6.0", preview=True)
    assert result["state"] == "succeeded" and result["action"] == "updated"
    assert result["version"] == "0.6.0" and result["retained_job_references"] == 1
    journal = updates._read(updates._directory(paths["home"]) / f"update-{result['id']}.json")
    assert journal["state"] == "succeeded" and journal["external_installer"]
    assert journal["plan"]["channel"] == "preview"
    work = updates._directory(paths["home"]) / f"work-{result['id']}"
    cached = work / journal["plan"]["release"]["asset"]
    assert cached.is_file() and dist._digest(cached) == journal["plan"]["release"]["sha256"]
    assert Path(journal["updater_command"][0]).is_file()
    assert not (paths["home"] / "runtime/update-switch.json").exists()
    assert environment["daemon"]["version"] == "0.6.0"
    assert updates.update_channel(paths["home"]) == "preview"
    with sqlite3.connect(paths["home"] / "state.sqlite3") as connection:
        assert json.loads(connection.execute("SELECT data FROM records WHERE id='ref-1'").fetchone()[0])["job_id"] == "remote-original"


@pytest.mark.asyncio
async def test_failed_candidate_preflight_leaves_original_manager_running(tmp_path, environment):
    await install_version(tmp_path, environment)
    baseline_stops = sum(call[0] == "stop" for call in environment["calls"])
    environment["preflight_fail"].add("0.6.0")
    result = await install_version(tmp_path, environment, "0.6.0")
    assert result["state"] != "succeeded" and result["version"] == "0.5.0"
    assert sum(call[0] == "stop" for call in environment["calls"]) == baseline_stops
    assert environment["daemon"]["running"] and environment["daemon"]["version"] == "0.5.0"
    assert dist.installation_status(environment["paths"]["install_dir"])["current_version"] == "0.5.0"


@pytest.mark.asyncio
async def test_final_verification_failure_recovers_old_version_and_reports_failure(tmp_path, environment):
    await install_version(tmp_path, environment)
    environment["verify_fail"].add("0.6.0")
    result = await install_version(tmp_path, environment, "0.6.0")
    assert result["state"] != "succeeded"
    assert result["recovery"]["state"] == "restored" and result["version"] == "0.5.0"
    assert environment["daemon"]["running"] and environment["daemon"]["version"] == "0.5.0"
    assert dist.installation_status(environment["paths"]["install_dir"])["current_version"] == "0.5.0"
    assert skill_install.skill_status(environment["paths"]["claude_dir"])["package_version"] == "0.5.0"


@pytest.mark.asyncio
async def test_failed_recovery_does_not_report_the_unrestored_old_version(tmp_path, environment, monkeypatch):
    await install_version(tmp_path, environment)
    environment["verify_fail"].add("0.6.0")
    activate = dist.activate_prepared

    async def fail_rollback(prepared, **options):
        if prepared["version"] == "0.5.0":
            raise RemoteError("rollback_failed", "The old version could not be reactivated")
        return await activate(prepared, **options)

    monkeypatch.setattr(dist, "activate_prepared", fail_rollback)
    result = await install_version(tmp_path, environment, "0.6.0")
    assert result["state"] == "failed" and result["recovery"]["state"] == "needs_attention"
    assert result["version"] == "0.6.0"
    assert dist.installation_status(environment["paths"]["install_dir"])["current_version"] == "0.6.0"


@pytest.mark.asyncio
async def test_fresh_startup_failure_reports_installed_but_blocked(tmp_path, environment):
    environment["verify_fail"].add("0.5.0")
    result = await install_version(tmp_path, environment)
    assert result["state"] == "blocked" and result["installed"]
    assert result["error"]["code"] == "update_verification_failed"
    assert "Final doctor failed" in result["message"]


@pytest.mark.asyncio
async def test_fresh_process_preflight_failure_does_not_install_skill_or_program(tmp_path, environment):
    environment["preflight_fail"].add("0.5.0")
    with pytest.raises(RemoteError) as caught:
        await install_version(tmp_path, environment)
    assert caught.value.code == "update_process_restricted"
    paths = environment["paths"]
    assert not dist.installation_status(paths["install_dir"])["installed"]
    assert not skill_install.skill_status(paths["claude_dir"])["installed"]
    assert environment["calls"] == [("preflight", "0.5.0")]


@pytest.mark.asyncio
@pytest.mark.parametrize("blocker", ["recovery_gate", "schedule_lock", "active_journal", "foreign_manager"])
async def test_existing_owner_or_pending_recovery_blocks_without_activation(tmp_path, environment, blocker):
    paths = environment["paths"]
    directory = updates._directory(paths["home"], create=True)
    lock = None
    if blocker == "recovery_gate":
        dist._json(paths["home"] / "runtime/update-switch.json", {"id": "f" * 32})
    elif blocker == "schedule_lock":
        lock = FileLock(str(directory / "schedule.lock"))
        lock.acquire()
    elif blocker == "active_journal":
        dist._json(directory / ("update-" + "a" * 32 + ".json"),
                   {"id": "a" * 32, "state": "queued", "created_at": time.time()})
    else:
        environment["daemon"] = {"running": True, "version": "0.3.0"}
    try:
        with pytest.raises(RemoteError) as caught:
            await install_version(tmp_path, environment)
        assert caught.value.code in {"update_recovery_required", "update_busy", "update_blocked"}
        assert not dist.installation_status(paths["install_dir"])["installed"]
        assert not skill_install.skill_status(paths["claude_dir"])["installed"]
        assert not environment["calls"]
    finally:
        if lock:
            lock.release()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["activity", "skill"])
async def test_upgrade_handles_activity_or_optional_skill_change_during_preparation(tmp_path, environment, monkeypatch, change):
    await install_version(tmp_path, environment)
    paths = environment["paths"]
    old_stops = sum(call[0] == "stop" for call in environment["calls"])
    original_health = dist._health
    edited_skill = paths["claude_dir"] / "skills/remote-mng/SKILL.md"

    async def change_after_initial_check(directory, manifest):
        result = await original_health(directory, manifest)
        if manifest["version"] == "0.6.0":
            if change == "activity":
                environment["daemon"]["update"] = {"ready": False, "blockers": [{"code": "active_sessions"}]}
            else:
                edited_skill.write_text("Concurrent user instructions: retain these bytes", encoding="utf-8")
        return result

    monkeypatch.setattr(dist, "_health", change_after_initial_check)
    result = await install_version(tmp_path, environment, "0.6.0")
    assert result["state"] == "succeeded"
    assert sum(call[0] == "stop" for call in environment["calls"]) == old_stops + 1
    assert environment["daemon"]["version"] == "0.6.0"
    if change == "skill":
        assert result["skill"]["integrity"] == "modified"
        assert edited_skill.read_text(encoding="utf-8") == "Concurrent user instructions: retain these bytes"


@pytest.mark.parametrize("state,exit_code", [("succeeded", 0), ("blocked", 1), ("failed", 1), ("interrupted", 1)])
def test_bootstrap_cli_preserves_explicit_options_and_truthful_exit_code(tmp_path, monkeypatch, capsys, state, exit_code):
    mocked = AsyncMock(return_value={"state": state, "version": "0.5.0"})
    monkeypatch.setattr(installer, "install", mocked)
    arguments = ["--json", "--home", str(tmp_path / "state"), "bootstrap", str(tmp_path / "release.zip"),
                 "--sha256", "a" * 64, "--repository", "owner/repo", "--tag", "v0.5.0",
                 "--install-dir", str(tmp_path / "install"), "--claude-dir", str(tmp_path / "claude"),
                 "--preview", "--no-start"]
    assert cli.main(arguments) == exit_code
    assert json.loads(capsys.readouterr().out)["state"] == state
    mocked.assert_awaited_once_with(str(tmp_path / "release.zip"), "a" * 64, home=str(tmp_path / "state"),
                                    install_dir=str(tmp_path / "install"), claude_dir=str(tmp_path / "claude"),
                                    repository="owner/repo", tag="v0.5.0", preview=True, no_start=True)


def test_bootstrap_cli_omits_context_for_owned_installation_discovery(monkeypatch, capsys):
    mocked = AsyncMock(return_value={"state": "succeeded"})
    monkeypatch.setattr(installer, "install", mocked)
    assert cli.main(["bootstrap", "release.zip", "--sha256", "a" * 64, "--repository", "owner/repo", "--tag", "v0.5.0", "--json"]) == 0
    capsys.readouterr()
    mocked.assert_awaited_once_with("release.zip", "a" * 64, home=None, install_dir=None, claude_dir=None,
                                    repository="owner/repo", tag="v0.5.0", preview=False, no_start=False)


def test_bootstrap_cli_forwards_custom_and_known_destinations(tmp_path, monkeypatch):
    mocked = AsyncMock(return_value={"state": "succeeded"})
    monkeypatch.setattr(installer, "install", mocked)
    parent = str(tmp_path / "Other Agent Skills")
    flags = ["--json", "bootstrap", "release.zip", "--sha256", "a" * 64, "--repository", "owner/repo", "--tag", "v0.28.0"]
    assert cli.main(flags + ["--agent", "codex", "--skill-dir", parent]) == 0
    assert mocked.await_args.kwargs["agents"] == ["codex"]
    assert mocked.await_args.kwargs["skill_dirs"] == [parent]
    selection = tmp_path / "install-selection.json"
    selection.write_text(json.dumps({"agents": ["hermes"], "skill_dirs": [parent]}), encoding="utf-8")
    assert cli.main(flags + ["--agent-selection-file", str(selection)]) == 0
    assert mocked.await_args.kwargs["agents"] == ["hermes"]
    assert cli.main(flags + ["--agent-selection-file", str(selection), "--agent", "codex"]) == 2
    assert mocked.await_count == 2


@pytest.mark.asyncio
async def test_offline_fresh_install_and_upgrade_keep_delivery_and_local_journal(tmp_path, environment, monkeypatch):
    from remote_mng import releases
    monkeypatch.setattr(releases, "get_release", lambda *args, **kwargs: pytest.fail("An offline installation must not discover releases"))
    first = await install_version(tmp_path, environment, offline=True, preview=True)
    paths = environment["paths"]
    assert first["state"] == "succeeded" and first["delivery"] == "offline"
    assert updates.update_delivery(paths["home"]) == "offline"
    seed_durable_state(paths["home"])
    result = await install_version(tmp_path, environment, "0.6.0", offline=True, preview=True)
    assert result["state"] == "succeeded" and result["retained_job_references"] == 1
    journal = updates._read(updates._directory(paths["home"]) / f"update-{result['id']}.json")
    assert journal["offline"] and journal["plan"]["offline"]
    assert journal["plan"]["delivery"] == "offline"
    status = await updates.update_status(**paths)
    assert status["delivery"] == "offline" and status["channel"] == "preview"
    assert not status["network_checked"] and not status["remote_checked"]


@pytest.mark.asyncio
async def test_repeating_online_bootstrap_can_resume_online_delivery(tmp_path, environment):
    await install_version(tmp_path, environment, offline=True)
    assert updates.update_delivery(environment["paths"]["home"]) == "offline"
    result = await install_version(tmp_path, environment)
    assert result["state"] == "succeeded" and result["action"] == "unchanged"
    assert updates.update_delivery(environment["paths"]["home"]) == "online"


@pytest.mark.asyncio
async def test_blocked_start_after_offline_install_keeps_offline_update_policy(tmp_path, environment):
    environment["verify_fail"].add("0.5.0")
    result = await install_version(tmp_path, environment, offline=True)
    assert result["state"] == "blocked" and result["installed"]
    assert updates.update_delivery(environment["paths"]["home"]) == "offline"


@pytest.mark.asyncio
@pytest.mark.parametrize("offline", [False, True])
async def test_failed_upgrade_preserves_original_offline_delivery(tmp_path, environment, offline):
    await install_version(tmp_path, environment, offline=True)
    environment["verify_fail"].add("0.6.0")
    result = await install_version(tmp_path, environment, "0.6.0", offline=offline)
    assert result["state"] == "failed" and result["recovery"]["state"] == "restored"
    assert updates.update_delivery(environment["paths"]["home"]) == "offline"


@pytest.mark.asyncio
async def test_offline_install_keeps_retained_local_rollback_available(tmp_path, environment, monkeypatch):
    monkeypatch.setattr(updates, "_release", lambda *args, **kwargs: pytest.fail("Local rollback must not discover releases"))
    await install_version(tmp_path, environment, offline=True)
    await install_version(tmp_path, environment, "0.6.0", offline=True)
    paths = environment["paths"]
    record = {"id": "f" * 32, "state": "queued", "offline": True, "plan": {
        "action": "rollback", "current_version": "0.6.0", "target_version": "0.5.0",
        "install_dir": str(paths["install_dir"]), "claude_dir": str(paths["claude_dir"]), "offline": True}}
    await updates._execute(paths["home"], record)
    assert record["state"] == "rolled_back" and record["version"] == "0.5.0"
    assert environment["daemon"]["running"] and environment["daemon"]["version"] == "0.5.0"
    assert updates.update_delivery(paths["home"]) == "offline"


@pytest.mark.asyncio
@pytest.mark.parametrize("running", [False, True])
async def test_offline_uv_binding_blocks_before_network_or_environment_mutation(tmp_path, environment, monkeypatch, running):
    from remote_mng import bootstrap_source, releases
    paths = environment["paths"]
    python = tmp_path / "uv-tools/remote-mng/Scripts/python.exe"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"original Python environment")
    receipt = python.parent.parent / "uv-receipt.toml"
    receipt.write_text("original uv receipt", encoding="utf-8")
    skill_install.install_skill(paths["claude_dir"], binding=[str(python), "-P", "-m", "remote_mng"])
    extension = paths["claude_dir"] / "remote-mng/USER.md"
    extension.parent.mkdir()
    extension.write_text("personal offline instructions", encoding="utf-8")
    original = {path: path.read_bytes() for path in [python, receipt, extension,
                paths["claude_dir"] / "skills/remote-mng/SKILL.md"]}
    environment["daemon"] = {"running": running, "version": "0.5.0",
                             "update": {"ready": True, "blockers": []}}
    daemon = copy.deepcopy(environment["daemon"])
    snapshot = AsyncMock(side_effect=AssertionError("Offline UV must not start source preparation"))
    monkeypatch.setattr(bootstrap_source, "prepare_existing_uv", snapshot)
    monkeypatch.setattr(releases, "get_release", lambda *args, **kwargs: pytest.fail("Offline UV must not contact GitHub"))
    with pytest.raises(RemoteError) as caught:
        await install_version(tmp_path, environment, "0.6.0", offline=True)
    assert caught.value.code == "offline_source_installation_unsupported"
    assert caught.value.details == {"source_mutation_attempted": False, "installation_changed": False,
                                    "network_checked": False}
    snapshot.assert_not_awaited()
    assert environment["daemon"] == daemon and environment["calls"] == []
    assert original == {path: path.read_bytes() for path in original}
    assert not dist.installation_status(paths["install_dir"])["installed"]
    assert not (updates._directory(paths["home"]) / "preferences.json").exists()


def test_bootstrap_cli_passes_offline_only_when_requested(monkeypatch, capsys):
    mocked = AsyncMock(return_value={"state": "succeeded"})
    monkeypatch.setattr(installer, "install", mocked)
    assert cli.main(["bootstrap", "release.zip", "--sha256", "a" * 64, "--repository", "owner/repo",
                     "--tag", "v0.6.0", "--offline", "--json"]) == 0
    capsys.readouterr()
    assert mocked.await_args.kwargs["offline"] is True

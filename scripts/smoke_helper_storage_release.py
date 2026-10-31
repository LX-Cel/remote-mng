"""Exercise reviewed Helper directory recovery with actual Linux/BusyBox Telnet.

The Telnet shell has an unwritable HOME; its separate file-transfer SSH account
points at a closed loopback port. All selected paths remain in the fixture's
owned temporary tree. Windows supports --wsl-python; Linux runs locally.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import time
import uuid

from remote_mng.runtime import command_prefix
from smoke_device_usability_release import PrivateManager, require
from smoke_helper_release import write_json
from smoke_telnet_auto_release import AutoTelnetFixture, TelnetFixtureHandle


class StorageTelnetFixture(AutoTelnetFixture):
    async def start(self):
        await super().start()
        readonly = self.remote_home / "readonly-home"
        readonly.mkdir(mode=0o500)
        self.telnet_home = readonly if os.geteuid() != 0 else Path("/proc")
        self.metadata.update(login_home=str(self.telnet_home),
                             selected_dir=str(self.remote_home / "selected-helper"),
                             alternate_dir=str(self.remote_home / "must-not-migrate"))
        write_json(self.control / "private-endpoint.json", self.metadata)


class StorageFixtureHandle(TelnetFixtureHandle):
    fixture_type = StorageTelnetFixture
    fixture_script = Path(__file__).resolve()

    async def start(self):
        await super().start()
        for _ in range(100):
            self.metadata = json.loads((self.control / "private-endpoint.json").read_text())
            if self.metadata.get("selected_dir"):
                break
            await asyncio.sleep(.05)
        require(bool(self.metadata.get("selected_dir")), "Storage fixture did not become ready")
        self.target["transfer"] = {"host": "127.0.0.1", "port": 9, "username": "Administrator"}


async def fixture_only(options):
    control = options.workdir.resolve()
    require(control.is_dir() and (control / "OWNER").is_file(), "Missing fixture ownership marker")
    fixture = StorageTelnetFixture(control, options.busybox)
    try:
        await fixture.start()
        deadline = time.monotonic() + options.hold_seconds
        while not (control / "STOP-FIXTURE").exists() and time.monotonic() < deadline:
            await asyncio.sleep(.2)
    finally:
        await fixture.close()


async def request(manager, target, action, params=None, error=None):
    async with manager.http.post(manager.origin + f"/ui/api/targets/{target}/{action}", json=params or {}) as response:
        payload = await response.json()
        code = payload.get("error", {}).get("code")
        if error:
            require(not payload.get("ok") and (error is True or code == error), "Expected storage failure differs: " + str(code))
            return payload["error"]
        require(response.status == 200 and payload.get("ok"), "Storage API failed: " + str(code))
        return payload["result"]


def selection(plan, path):
    return {"plan_id": plan["plan_id"], "path": path, "expected_revision": plan["revision"],
            "expected_target_generation": plan["target_generation"], "confirmed": True}


async def scenario(options, base):
    started = time.monotonic()
    fixture = StorageFixtureHandle(base, options)
    manager = PrivateManager(base, [str(options.binary.resolve())] if options.binary else command_prefix(), bool(options.binary))
    manager.environment.update(HOME=str(base / "user"), USERPROFILE=str(base / "user"),
        APPDATA=str(base / "user/appdata"), LOCALAPPDATA=str(base / "user/localappdata"),
        XDG_CONFIG_HOME=str(base / "user/config"), XDG_DATA_HOME=str(base / "user/data"),
        XDG_CACHE_HOME=str(base / "user/cache"))
    result = {"state": "failed", "checks": [], "real_targets": False, "manager_platform": sys.platform,
              "default_install_changed": False, "default_home_changed": False, "busybox_only_path": bool(options.busybox)}
    target, phase = "storage-recovery-lab", "start"
    try:
        await fixture.start()
        await manager.start()
        runtime = await manager.run_binary("runtime-info")
        require(not options.binary or runtime["frozen"], "--binary must select a frozen runtime")
        require(not options.expected_version or runtime["version"] == options.expected_version, "Runtime version differs")
        result.update(version=runtime["version"], frozen=runtime["frozen"],
                      binary_sha256=hashlib.sha256(options.binary.read_bytes()).hexdigest() if options.binary else None)
        await manager.admin("target.save", {"name": target, "mode": "create", "config": fixture.target,
            "remember_password": False, "dry_run": False, "expected_revision": (await manager.admin())["revision"]})
        phase = "unwritable_default"
        error = await request(manager, target, "helper/install", error="helper_directory_unwritable")
        details = error.get("details", {})
        require(details.get("execution", {}).get("protocol") == "telnet", "Installation failure lacks current Telnet identity evidence")
        require(details.get("execution", {}).get("uid") is not None, "Installation failure lacks actual UID")
        result["checks"].append("readonly_home_failure_identifies_current_telnet_account")
        phase = "read_only_review"
        before = await manager.admin()
        selected = fixture.metadata["selected_dir"]
        plan = await request(manager, target, "helper/storage", {"paths": [selected]})
        require(plan["execution"]["protocol"] == "telnet" and plan["execution"]["home"] == fixture.metadata["login_home"],
                "Storage probe does not describe current Telnet execution")
        require(plan["relocation"]["allowed"], "Fresh device unexpectedly blocked relocation")
        candidate = next(item for item in plan["candidates"] if item["resolved_path"] == selected)
        require(candidate["writable"] is True and candidate["persistence"] == "volatile", "Writable volatile candidate not explained")
        require((await manager.admin())["revision"] == before["revision"], "Storage preview changed configuration")
        require((await fixture.execute("test ! -e " + shlex.quote(selected) + " && printf absent")).strip() == "absent",
                "Storage preview created the final installation directory")
        result["checks"].append("probe_reviews_writable_volatile_path_without_configuration_or_install_changes")
        phase = "confirmed_install"
        params = selection(plan, selected)
        await request(manager, target, "helper/storage/install", {**params, "confirmed": False}, error=True)
        await request(manager, target, "helper/storage/install", params)
        health = await request(manager, target, "health")
        require(health.get("space_ready") and health.get("resolved_helper_dir") == selected, "Confirmed storage installation failed health")
        config = next(item["config"] for item in (await manager.admin())["targets"] if item["name"] == target)
        require(config["helper_dir"] == selected and config["transfer"] == fixture.target["transfer"], "Recovery changed the separate transfer account")
        await request(manager, target, "helper/storage/install", params, error=True)
        result["checks"].append("explicit_confirmed_selection_installs_on_telnet_and_duplicate_plan_is_not_replayed")
        phase = "preserve_history"
        job = "storage-history"
        await manager.run_binary("job", "start", target, "printf preserved-history", "--job-id", job)
        for _ in range(50):
            status = await manager.run_binary("job", "status", target, job)
            logs = await manager.run_binary("job", "logs", target, job)
            if status.get("state") == "succeeded" and logs.get("eof"):
                break
            await asyncio.sleep(.1)
        require(status.get("state") == "succeeded" and logs.get("data") == "preserved-history", "Original job evidence unavailable")
        alternate = fixture.metadata["alternate_dir"]
        blocked = await request(manager, target, "helper/storage", {"paths": [alternate]})
        require(blocked["relocation"]["allowed"] is False, "Installed helper/history must block silent relocation")
        await request(manager, target, "helper/storage/install", selection(blocked, alternate), error=True)
        require((await manager.run_binary("job", "logs", target, job))["data"] == "preserved-history", "Blocked relocation changed original history")
        require((await fixture.execute("test ! -e " + shlex.quote(alternate) + " && printf absent")).strip() == "absent", "Rejected relocation created new storage")
        result["checks"].append("finished_job_and_existing_helper_block_directory_change_without_losing_history")
        result["state"] = "passed"
    except Exception as exc:
        result["error"] = {"phase": phase, "type": type(exc).__name__, "code": getattr(exc, "code", None),
                           "message": str(exc) if isinstance(exc, AssertionError) else "Inspect the isolated fixture log"}
    finally:
        errors = []
        try:
            await manager.stop()
        except Exception:
            errors.append("manager_shutdown")
        try:
            result["fixture_cleanup"] = await fixture.close()
        except Exception:
            errors.append("fixture_shutdown")
        result["cleanup"] = {"manager_stopped": manager.daemon is None or manager.daemon.returncode is not None, "errors": errors}
        if errors:
            result["state"] = "failed"
        result["elapsed_seconds"] = round(time.monotonic() - started, 2)
    return result


async def smoke(options):
    if options.workdir:
        base = options.workdir.resolve()
        require(not base.exists(), "--workdir must be a new isolated directory")
        base.mkdir(parents=True)
        (base / "OWNER").write_text(uuid.uuid4().hex, encoding="ascii")
        return await scenario(options, base)
    with tempfile.TemporaryDirectory(prefix="rmg-storage-smoke-") as temporary:
        base = Path(temporary)
        (base / "OWNER").write_text(uuid.uuid4().hex, encoding="ascii")
        return await scenario(options, base)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--expected-version")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--workdir", type=Path)
    parser.add_argument("--hold-seconds", type=int, default=600)
    parser.add_argument("--fixture-only", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--wsl-distribution", default="Ubuntu")
    parser.add_argument("--wsl-python")
    parser.add_argument("--busybox")
    options = parser.parse_args()
    if options.fixture_only:
        asyncio.run(fixture_only(options))
    else:
        result = asyncio.run(smoke(options))
        if options.output:
            options.output.parent.mkdir(parents=True, exist_ok=True)
            write_json(options.output, result)
        print(json.dumps(result, ensure_ascii=True))
        raise SystemExit(0 if result["state"] == "passed" else 1)

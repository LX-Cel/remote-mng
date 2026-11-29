"""Device-card actions stay bound across same-name configuration replacement."""
import copy
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from remote_mng.core import Manager
from remote_mng.errors import RemoteError


@pytest_asyncio.fixture
async def administration(tmp_path):
    manager = Manager(tmp_path / "state")
    manager.config.put("lab", {"protocol": "telnet", "host": "lab.invalid", "shell": "unknown",
                               "connect_timeout": 15.0, "transfer_timeout": 3600.0})
    yield manager.console.administration
    await manager.close()


def revision(admin):
    return admin.config._revision(admin.config.read())


def action(admin, **overrides):
    return {"name": "lab", "patch": {"shell": "posix"}, "expected_revision": revision(admin),
            "expected_target_generation": admin.manager.lifecycle.current("lab"),
            "dry_run": False, **overrides}


def recreate_same_device(admin):
    original = copy.deepcopy(admin.config.read()["targets"]["lab"])
    admin.config.remove("lab")
    admin.config.put("lab", original)


@pytest.mark.parametrize("dry_run", [True, False])
async def test_same_name_recreation_rejects_stale_card_even_with_identical_revision(administration, dry_run):
    admin = administration
    params = action(admin, dry_run=dry_run)
    recreate_same_device(admin)
    assert revision(admin) == params["expected_revision"]
    assert admin.manager.lifecycle.current("lab") != params["expected_target_generation"]
    before = admin.config.read()
    audits = admin.manager.store.list("console_audit")
    backups = admin.backups()

    with pytest.raises(RemoteError) as rejected:
        await admin.call("target.patch", params)

    assert rejected.value.code == "target_binding_changed"
    assert admin.config.read() == before
    assert admin.manager.store.list("console_audit") == audits
    assert admin.backups() == backups


async def test_apply_rechecks_generation_after_successful_preview(administration):
    admin = administration
    params = action(admin)
    preview = await admin.call("target.patch", {**params, "dry_run": True})
    assert preview["config"]["shell"] == "posix"
    assert admin.config.target("lab")["shell"] == "unknown"
    recreate_same_device(admin)

    with pytest.raises(RemoteError) as rejected:
        await admin.call("target.patch", params)

    assert rejected.value.code == "target_binding_changed"
    assert admin.config.target("lab")["shell"] == "unknown"


async def test_generation_check_and_commit_hold_same_configuration_lock(administration, monkeypatch):
    from remote_mng import administration as module

    admin = administration
    params = action(admin)
    checked = []
    require = admin.manager.lifecycle.require
    write = module.atomic_json

    def require_locked(name, generation):
        assert admin.config.lock.is_locked
        checked.append((name, generation))
        return require(name, generation)

    def write_locked(path, document):
        if path == admin.config.path:
            assert admin.config.lock.is_locked
            assert checked == [("lab", params["expected_target_generation"])]
        return write(path, document)

    monkeypatch.setattr(admin.manager.lifecycle, "require", require_locked)
    monkeypatch.setattr(module, "atomic_json", write_locked)
    result = await admin.call("target.patch", params)
    assert result["config"]["shell"] == "posix"
    assert admin.manager.lifecycle.current("lab") == params["expected_target_generation"]


async def test_legacy_call_without_generation_still_uses_revision_guard(administration):
    admin = administration
    params = action(admin)
    params.pop("expected_target_generation")
    result = await admin.call("target.patch", params)
    assert result["config"]["shell"] == "posix"
    with pytest.raises(RemoteError) as conflict:
        await admin.call("target.patch", params)
    assert conflict.value.code == "config_conflict"


@pytest.mark.parametrize("generation", [None, "", False, 123, [], {}])
async def test_invalid_explicit_generation_cannot_disable_binding_guard(administration, generation):
    admin = administration
    params = action(admin, expected_target_generation=generation)
    before = admin.config.read()
    with pytest.raises(RemoteError) as invalid:
        await admin.call("target.patch", params)
    assert invalid.value.code == "invalid_argument"
    assert admin.config.read() == before


@pytest.mark.parametrize("stale", ["revision", "generation"])
async def test_helper_health_rejects_stale_card_before_remote_access(administration, monkeypatch, stale):
    from remote_mng.jobs import JobClient

    admin = administration
    params = {"expected_revision": revision(admin),
              "expected_target_generation": admin.manager.lifecycle.current("lab")}
    if stale == "generation":
        recreate_same_device(admin)
        assert revision(admin) == params["expected_revision"]
        expected_error = "target_binding_changed"
    else:
        current = admin.config.target("lab")
        admin.config.put("lab", {**current, "encoding": "ascii"})
        assert admin.manager.lifecycle.current("lab") == params["expected_target_generation"]
        expected_error = "config_conflict"
    health = AsyncMock(side_effect=AssertionError("A stale card must not access the device"))
    monkeypatch.setattr(JobClient, "health", health)

    with pytest.raises(RemoteError) as rejected:
        await admin.manager.job_health("lab", **params)

    assert rejected.value.code == expected_error
    health.assert_not_awaited()
    assert admin.manager.store.list("storage_health") == []
    assert not admin.manager.lifecycle.activity_tasks()


@pytest.mark.parametrize("guarded", [True, False])
async def test_helper_health_accepts_current_card_and_legacy_parameters(administration, monkeypatch, guarded):
    from remote_mng.jobs import JobClient

    admin = administration
    generation = admin.manager.lifecycle.current("lab")
    params = {"expected_revision": revision(admin), "expected_target_generation": generation} if guarded else {}
    health = AsyncMock(return_value={"space_ready": True, "free_bytes": 1048576})
    monkeypatch.setattr(JobClient, "health", health)

    result = await admin.manager.job_health("lab", **params)

    health.assert_awaited_once()
    assert result["state"] == "ready" and result["available"]
    assert result["target_generation"] == generation
    assert admin.manager.store.list("storage_health")[0]["target_generation"] == generation
    assert not admin.manager.lifecycle.activity_tasks()

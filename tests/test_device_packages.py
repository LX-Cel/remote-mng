"""Device package review and recovery are local and preserve existing bindings."""
import json
import sqlite3

import pytest

from remote_mng.core import Manager
from remote_mng.device_package_format import export_device, make_package
from remote_mng.errors import RemoteError


def service(manager):
    return manager.console.administration.device_packages


def groups(manager):
    return manager.console.administration.device_groups


def snapshot(manager):
    targets = manager.config.read().get("targets", {})
    return groups(manager).snapshot(manager.lifecycle.generations_for(targets, reconcile=False))


def bundle(*devices):
    return make_package([export_device(*device) for device in devices])


def review(manager, package, **choices):
    return service(manager).call("preview", {"package": package, **choices})


def apply(manager, package, plan, *, request_id="reviewed-import", **choices):
    return service(manager).call("import", {"package": package, **choices, "plan_id": plan["plan_id"],
                                             "request_id": request_id})


@pytest.fixture
async def destination(tmp_path):
    manager = Manager(tmp_path)
    yield manager
    await manager.close()


async def test_groups_and_independent_paths_round_trip_without_credentials(tmp_path, monkeypatch):
    source = Manager(tmp_path / "source")
    destination = Manager(tmp_path / "destination")
    # Neither preview nor commit should leave the manager to check a route.
    monkeypatch.setattr(destination, "connection_target", lambda *a, **k: pytest.fail("unexpected remote operation"))
    try:
        source.config.put("console", {"protocol": "telnet", "host": "tty.invalid", "port": 2320,
                                      "login_steps": [{"expect": "Gate", "send": "never-share-this-command"}],
                                      "transfer": {"host": "files.invalid", "username": "upload",
                                                   "port": 2204, "password_env": "LOCAL_UPLOAD_CRED"}})
        source.config.put("ssh", {"host": "host.invalid", "username": "dev", "ssh_config": [],
                                  "jump": {"host": "hop.invalid", "username": "hop",
                                           "port": 2002, "client_keys": ["local-key-only"]}})
        selections = [{"name": name, "generation": source.lifecycle.current(name)} for name in ("console", "ssh")]
        groups(source).call("device_group.create", {"name": "实验室", "targets": selections, "expected_revision": 0})
        exported = service(source).call("export", {"names": ["console", "ssh"]})
        package = exported["package"]
        contents = json.dumps(package)
        assert exported["count"] == 2
        for secret in ("never-share-this-command", "LOCAL_UPLOAD_CRED", "local-key-only"):
            assert secret not in contents
        writes = destination.store.db.total_changes
        plan = review(destination, package)
        assert destination.store.db.total_changes == writes and not destination.config.path.exists()
        assert [row["endpoint"]["host"] for row in plan["rows"]] == ["tty.invalid", "host.invalid"]
        assert plan["counts"] == {"new": 2, "duplicate": 0, "conflict": 0, "skipped": 0}
        receipt = apply(destination, package, plan)
        assert receipt["remote_checked"] is False and receipt["imported"] == ["console", "ssh"]
        current = destination.config.target("console")
        assert current["protocol"] == "telnet"
        assert current["transfer"]["host"] == "files.invalid" and current["transfer"]["port"] == 2204
        assert destination.config.target("ssh")["jump"]["host"] == "hop.invalid"
        members = snapshot(destination)
        assert members["groups"][0]["name"] == "实验室"
        assert set(members["members"]) == {"console", "ssh"}
        generation = destination.lifecycle.current("console")
        with pytest.raises(RemoteError) as exc:
            service(destination).guard_connection(generation, current, channel="terminal")
        assert exc.value.code == "device_import_setup_required"
        service(destination).guard_connection(generation, current, channel="transfer")
        reshared = service(destination).call("export", {"names": ["console"]})["package"]
        assert {"route": "target", "kind": "login_flow"} in reshared["devices"][0]["requirements"]
        assert review(destination, package)["counts"]["duplicate"] == 2
    finally:
        await source.close()
        await destination.close()


def test_duplicate_and_default_skip_preserve_existing_devices(destination):
    destination.config.put("same", {"host": "same.invalid", "password_env": "LOCAL_SECRET"})
    destination.config.put("conflict", {"host": "present.invalid"})
    bound = destination.lifecycle.current("conflict")
    package = bundle(("same", {"host": "same.invalid"}), ("conflict", {"host": "other.invalid"}),
                     ("new", {"host": "other.invalid"}))
    shown = review(destination, package)
    assert [row["state"] for row in shown["rows"]] == ["duplicate", "conflict", "new"]
    result = apply(destination, package, shown)
    assert result["imported"] == ["new"]
    assert destination.config.target("same")["password_env"] == "LOCAL_SECRET"
    assert destination.lifecycle.current("conflict") == bound
    assert destination.config.target("conflict")["host"] == "present.invalid"
    assert apply(destination, package, shown) == result
    renamed = {"conflict": "reviewed-副本"}
    applied = apply(destination, package, review(destination, package, renames=renamed),
                    request_id="renamed-import", renames=renamed)
    assert applied["imported"] == ["reviewed-副本"]
    assert destination.lifecycle.current("reviewed-副本") != bound
    assert destination.config.target("reviewed-副本")["host"] == "other.invalid"


def test_preview_invalidates_on_group_edit_and_preserves_request_identity(destination):
    package = bundle(("lab", {"host": "fixture.invalid"}, "实验室"))
    original = review(destination, package)
    groups(destination).call("device_group.create", {"name": "实验室", "targets": [], "expected_revision": 0})
    writes = destination.store.db.total_changes
    with pytest.raises(RemoteError) as stale:
        apply(destination, package, original)
    assert stale.value.code == "device_import_plan_changed"
    assert destination.store.db.total_changes == writes and not destination.config.path.exists()
    fresh = review(destination, package)
    assert fresh["rows"][0]["group_action"] == "existing"
    apply(destination, package, fresh)
    with pytest.raises(RemoteError) as conflict:
        apply(destination, package, fresh, skip=["lab"])
    assert conflict.value.code == "request_conflict"


def test_import_route_requirements_survive_identity_edit_until_restored(destination):
    package = bundle(("lab", {"host": "fixture.invalid", "ssh_config": ["local-ssh-config"]}))
    apply(destination, package, review(destination, package))
    old = destination.lifecycle.current("lab")
    current = destination.config.snapshot("lab")
    destination.config.patch("lab", {"username": "tester"}, current["revision"], dry_run=False)
    edited = destination.lifecycle.current("lab")
    assert edited != old and service(destination).requirements_for(old, current["config"]) == []
    config = destination.config.target("lab")
    with pytest.raises(RemoteError) as blocked:
        service(destination).guard_connection(edited, config, channel="terminal")
    assert {"route": "target", "kind": "ssh_config"} in blocked.value.details["requirements"]
    current = destination.config.snapshot("lab")
    destination.config.patch("lab", {"ssh_config": ["reviewed-local-config"]}, current["revision"], dry_run=False)
    service(destination).guard_connection(destination.lifecycle.current("lab"),
                                          destination.config.target("lab"), channel="terminal")


async def test_failure_after_config_publish_recovers_groups_and_same_receipt(tmp_path, monkeypatch):
    manager = Manager(tmp_path)
    package = bundle(("one", {"host": "one.invalid", "password_env": "LOCAL_ONLY"}, "一"),
                     ("two", {"host": "two.invalid"}, "二"))
    try:
        plan = review(manager, package)
        change = groups(manager)._change

        def stop_second(action, params, generations):
            if params.get("name") == "二":
                raise sqlite3.OperationalError("simulated second group failure")
            return change(action, params, generations)

        monkeypatch.setattr(groups(manager), "_change", stop_second)
        with pytest.raises(RemoteError) as partial:
            apply(manager, package, plan)
        assert partial.value.code == "device_import_retry_required"
        assert snapshot(manager)["groups"] == []
        assert set(manager.config.read()["targets"]) == {"one", "two"}
        pending_generation = manager.lifecycle.current("one")
        assert {"route": "target", "kind": "password"} in service(manager).requirements_for(
            pending_generation, manager.config.target("one"))
    finally:
        await manager.close()

    recovered = Manager(tmp_path)
    try:
        assert set(snapshot(recovered)["members"]) == {"one", "two"}
        receipt = apply(recovered, package, plan)
        assert receipt["state"] == "succeeded" and receipt["imported"] == ["one", "two"]
        assert recovered.lifecycle.current("one") == pending_generation
        assert apply(recovered, package, plan) == receipt
    finally:
        await recovered.close()


async def test_restart_does_not_replay_unpublished_config(tmp_path, monkeypatch):
    import remote_mng.device_packages as module

    old = Manager(tmp_path)
    original = module.atomic_json
    package = bundle(("lab", {"host": "fixture.invalid"}, "实验室"))
    try:
        plan = review(old, package)

        def fail_publish(path, data):
            if path == old.config.path:
                raise OSError("simulated replace failure")
            original(path, data)

        with monkeypatch.context() as patch:
            patch.setattr(module, "atomic_json", fail_publish)
            with pytest.raises(RemoteError) as failed:
                apply(old, package, plan)
            assert failed.value.code == "device_import_retry_required"
    finally:
        await old.close()
    recovered = Manager(tmp_path)
    try:
        assert recovered.config.read()["targets"] == {}
        assert snapshot(recovered)["groups"] == []
        assert apply(recovered, package, plan)["imported"] == ["lab"]
    finally:
        await recovered.close()

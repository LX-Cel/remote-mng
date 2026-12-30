"""Local groups are separate from remote identities, tasks and transfer authorization."""
import asyncio

import pytest

from remote_mng.core import Manager
from remote_mng.config import atomic_json
from remote_mng.errors import RemoteError
from test_console_files import files_ui, finished, headers, intent, post, stage  # noqa: F401


async def group(manager, action, **params):
    return await manager.dispatch("console.call", {"action": "device_group." + action, "params": params})


def device(manager, name):
    return {"name": name, "generation": manager.lifecycle.current(name)}


@pytest.fixture
async def manager(tmp_path):
    instance = Manager(tmp_path)
    for alias in ("lab", "server"):
        instance.config.put(alias, {"host": alias + ".invalid"})
    yield instance
    await instance.close()


async def test_reviewed_selection_is_one_read_only_snapshot(manager):
    flat = manager.target_list()
    bound = await manager.dispatch("target.list", {"with_identity": True})
    assert bound == [{**row, **manager.target_check_binding(row["name"]),
                      "workflow_actions": ["exec", "job", "session", "download", "upload"], "runnable_tests": []} for row in flat]
    manager.lifecycle.deleting.add("lab")
    try:
        row = next(r for r in manager.target_list(with_identity=True) if r["name"] == "lab")
        assert row["binding_state"] == "unavailable" and "target_generation" not in row
        assert manager.target_list() == flat
    finally:
        manager.lifecycle.deleting.remove("lab")
    with pytest.raises(RemoteError, match="boolean"):
        manager.target_list(with_identity=1)


async def test_rename_is_reversible_and_keeps_live_target_bindings(manager):
    before = manager.target_check_binding("lab")
    args = {"name": "lab", "display_name": " 1 号开发板 ", "expected_display_name": "lab",
            "expected_target_generation": before["target_generation"]}
    rename = {"action": "target.rename", "params": args}
    result = await manager.dispatch("console.call", rename)
    assert result["display_name"] == "1 号开发板" and result["name"] == "lab"
    assert manager.target_check_binding("lab") == before
    assert (await manager.dispatch("console.call", rename))["display_name"] == "1 号开发板"
    for include_identity in (False, True):
        listed = await manager.dispatch("target.list", {"with_identity": include_identity})
        device = next(row for row in listed if row["name"] == "lab")
        assert device["display_name"] == "1 号开发板"
        assert ("target_generation" in device) == include_identity
    detail = await manager.dispatch("console.call", {"action": "target.get", "params": {"name": "lab"}})
    assert detail["display_name"] == "1 号开发板"
    with pytest.raises(RemoteError) as stale:
        await manager.dispatch("console.call", {**rename, "params": {**args, "display_name": "新名字"}})
    assert stale.value.code == "display_name_changed"
    assert stale.value.details["current_display_name"] == "1 号开发板"
    assert stale.value.details["target_generation"] == before["target_generation"]
    args["expected_display_name"] = "1 号开发板"
    for label in ("server", "a\nb", "  ", "a\u202e"):
        with pytest.raises(RemoteError):
            await manager.dispatch("console.call", {**rename, "params": {**args, "display_name": label}})
    args["display_name"] = "lab"
    assert (await manager.dispatch("console.call", rename))["display_name"] == "lab"
    args.update(display_name="开发板", expected_display_name="lab")
    await manager.dispatch("console.call", rename)
    manager.config.remove("lab")
    manager.config.put("lab", {"host":"lab.invalid"})
    with pytest.raises(RemoteError) as replaced:
        await manager.dispatch("console.call", rename)
    assert replaced.value.code == "target_binding_changed"
    assert "开发板" not in str(manager.target_list(with_identity=True))


async def test_edit_keeps_the_label_without_reusing_the_previous_binding(manager):
    original = manager.target_check_binding("lab")
    await manager.dispatch("console.call", {"action": "target.rename", "params": {
        "name": "lab", "display_name": "板子 A",
        "expected_target_generation": original["target_generation"]}})
    changed = await manager.dispatch("console.call", {"action": "target.patch", "params": {
        "name": "lab", "patch": {"port": 2022}, "expected_revision": manager.config.snapshot("lab")["revision"],
        "expected_target_generation": original["target_generation"], "dry_run": False}})
    assert changed["target_generation"] != original["target_generation"]
    assert changed["display_name"] == "板子 A"
    assert changed["target_config_fingerprint"] == manager.target_check_binding("lab")["target_config_fingerprint"]
    assert original["target_generation"] not in manager.lifecycle.names.labels()
    assert (await manager.dispatch("console.call", {"action": "target.get", "params": {"name": "lab"}}))["display_name"] == "板子 A"


async def test_edit_preview_and_apply_are_bound_to_the_original_device(manager):
    before = manager.target_check_binding("lab")
    version = manager.config.snapshot("lab")
    async def edit(config, dry=True):
        return await manager.dispatch("console.call", {"action": "target.save", "params": {
            "name": "lab", "config": {**version["config"], **config}, "mode": "replace",
            "expected_target_generation": before["target_generation"],
            "expected_target_config_fingerprint": before["target_config_fingerprint"],
            "expected_revision": version["revision"], "dry_run": dry}})
    assert (await edit({"encoding": "ascii"}))["changed_channels"] == []
    assert (await edit({"transfer": {"host": "file.invalid"}}))["changed_channels"] == ["file"]
    assert (await edit({"username": "u"}))["changed_channels"] == ["terminal", "file"]
    manager.config.remove("lab")
    manager.config.put("lab", {"host": "lab.invalid"})
    assert manager.config.snapshot("lab")["revision"] == version["revision"]
    with pytest.raises(RemoteError) as stale:
        await edit({"encoding": "ascii"}, dry=False)
    assert stale.value.code == "target_binding_changed"


async def test_legacy_add_cannot_shadow_a_renamed_device(manager):
    await manager.dispatch("console.call", {"action": "target.rename", "params": {
        "name": "lab", "display_name": "Tester",
        "expected_target_generation": manager.target_check_binding("lab")["target_generation"]}})
    with pytest.raises(RemoteError) as clash:
        manager.config.put("tester", {"host": "another.invalid"})
    assert clash.value.code == "display_name_exists"


async def test_create_with_friendly_name_returns_script_id_without_changing_preview(manager):
    async def save(dry):
        return await manager.dispatch("console.call", {"action": "target.save", "params": {
            "name": "1 号开发板", "mode": "create", "config": {"host": "device.invalid"},
            "expected_revision": manager.config.snapshot("lab")["revision"], "dry_run": dry}})

    preview = await save(True)
    assert preview["name"] == "1-号开发板" and preview["display_name"] == "1 号开发板"
    assert len(manager.target_list()) == 2
    created = await save(False)
    assert created["name"] == preview["name"]
    found = next(row for row in manager.target_list(with_identity=True) if row["name"] == created["name"])
    assert found["display_name"] == "1 号开发板"
    assert "display_name" not in found["config"]
    with pytest.raises(RemoteError) as duplicate:
        await save(False)
    assert duplicate.value.code == "target_exists"


async def test_create_rename_move_and_dissolve_share_one_snapshot(manager):
    assert await group(manager, "list") == {"revision": 0, "groups": [], "members": {}}
    flat = manager.target_list()
    before = manager.config.path.read_bytes()
    original_binding = manager.target_check_binding("lab")
    title = "硬件 Lab"
    lab = device(manager, "lab")
    server = device(manager, "server")
    added = await group(manager, "create", expected_revision=0, name=" " + title + " ", targets=[lab, server])
    group_id = added["group_id"]
    assert added["groups"] == [{"name": title, "id": group_id}]
    assert added["members"] == {"lab": group_id, "server": group_id}
    with pytest.raises(RemoteError) as duplicate:
        await group(manager, "create", expected_revision=1, name="硬件 LAB", targets=[])
    assert duplicate.value.code == "group_name_exists"
    with pytest.raises(RemoteError) as reserved:
        await group(manager, "rename", expected_revision=1, group_id=group_id, name=" 未分组 ")
    assert reserved.value.code == "invalid_group_name"
    renamed = await group(manager, "rename", expected_revision=1, group_id=group_id, name="硬件验证")
    assert renamed["groups"] == [{"name": "硬件验证", "id": group_id}]
    with pytest.raises(RemoteError) as conflict:
        await group(manager, "move", group_id=None, expected_revision=1, targets=[server])
    assert conflict.value.code == "group_conflict" and conflict.value.details["revision"] == 2
    emptied = await group(manager, "move", group_id=None, expected_revision=2, targets=[server])
    assert emptied["members"] == {"lab": group_id}
    same = await group(manager, "move", group_id=None, expected_revision=3, targets=[server])
    assert same == emptied
    second = await group(manager, "create", expected_revision=3, name="空组")
    assert second["revision"] == 4
    reassigned = await group(manager, "move", expected_revision=4, group_id=second["group_id"], targets=[lab])
    assert reassigned["members"] == {"lab": second["group_id"]}
    with manager.lifecycle.activity("lab", "job.status"):
        end = await group(manager, "dissolve", expected_revision=5, group_id=second["group_id"])
    assert end["members"] == {} and end["groups"] == renamed["groups"]
    assert manager.target_list() == flat and manager.target_check_binding("lab") == original_binding
    assert manager.config.path.read_bytes() == before
    assert await group(manager, "list") == (await manager.console.call("state"))["device_groups"]


async def test_batch_rejects_stale_generation_and_never_partially_creates_or_moves(manager):
    lab = device(manager, "lab")
    old = device(manager, "server")
    config = manager.config.target("server")
    manager.config.remove("server")
    manager.config.put("server", config)
    current = await group(manager, "create", expected_revision=0, name="机房")
    targets = [lab, old]
    for action, params in [("create", {"name": "新组"}), ("move", {"group_id": current["group_id"]})]:
        with pytest.raises(RemoteError) as stale:
            await group(manager, action, expected_revision=1, targets=targets, **params)
        assert stale.value.code == "target_binding_changed"
        assert (await group(manager, "list")) == {"revision": 1, "members": {}, "groups": current["groups"]}
    with pytest.raises(RemoteError) as missing_destination:
        await group(manager, "move", expected_revision=1, targets=[lab])
    assert missing_destination.value.code == "invalid_argument"


async def test_group_view_survives_a_manager_restart_without_changing_agent_visibility(tmp_path):
    first = Manager(tmp_path)
    try:
        first.config.put("lab", {"host": "lab.invalid"})
        created = await group(first, "create", name="实验室", expected_revision=0, targets=[device(first, "lab")])
        gid = created["group_id"]
        groups = first.console.administration.device_groups
        groups.set_folded([gid, ""], True)
        before = await group(first, "list")
        assert before["revision"] == 1 and before["members"]["lab"] == gid
    finally:
        await first.close()
    restarted = Manager(tmp_path)
    try:
        groups = restarted.console.administration.device_groups
        assert groups.folded_groups() == ["", gid]
        assert await group(restarted, "list") == before
        await group(restarted, "dissolve", expected_revision=1, group_id=gid)
        groups.set_folded([gid, ""], True)
        assert groups.folded_groups() == []
    finally:
        await restarted.close()


async def test_fold_preferences_are_local_deltas_and_do_not_change_device_authority(files_ui):  # noqa: F811
    client, manager, calls = files_ui
    binding = manager.target_check_binding("lab")
    first = await group(manager, "create", name="一", expected_revision=0, targets=[device(manager, "lab")])
    second = await group(manager, "create", name="二", expected_revision=1)
    visible = await group(manager, "list")
    ids = [first["group_id"], second["group_id"]]

    async def display(groups, folded):
        response = await client.post("/ui/api/device-groups/view", json={"groups": groups, "folded": folded},
                                     headers=headers(client))
        return await response.json()

    for invalid in (None, [], ["alias"], [ids[0], 7], ["a" * 33], [[1]]):
        assert (await display(invalid, True))["error"]["code"] == "invalid_params"
    assert (await display(ids, 1))["error"]["code"] == "invalid_params"
    assert (await display(ids, True))["ok"]
    assert (await display([ids[0]], False))["ok"]
    assert (await display([ids[0]], False))["ok"]
    state = await client.get("/ui/api/admin", headers=headers(client))
    result = (await state.json())["result"]
    assert result["folded_groups"] == [ids[1]]
    assert result["device_groups"] == visible == await group(manager, "list")
    assert manager.target_check_binding("lab") == binding
    assert not calls
    manager.maintenance = True
    try:
        assert (await display(ids, False))["error"]["code"] == "update_in_progress"
    finally:
        manager.maintenance = False
    assert manager.console.administration.device_groups.folded_groups() == [ids[1]]


async def test_group_membership_survives_restart_and_is_retired_with_original_device(tmp_path):
    first = Manager(tmp_path)
    try:
        config = {"host": "lab.invalid"}
        first.config.put("lab", config)
        created = await group(first, "create", name="实验室", expected_revision=0, targets=[device(first, "lab")])
    finally:
        await first.close()
    manager = Manager(tmp_path)
    try:
        snapshot = await group(manager, "list")
        assert snapshot["groups"] == created["groups"] and snapshot["members"] == created["members"]
        manager.config.remove("lab")
        manager.config.put("lab", config)
        now = await group(manager, "list")
        assert now["revision"] == 2 and now["groups"] == created["groups"] and now["members"] == {}
        assert not manager.store.db.execute("SELECT generation FROM device_group_members").fetchall()
    finally:
        await manager.close()


async def test_concurrent_edits_require_review_of_winning_revision(manager):
    results = await asyncio.gather(
        group(manager, "create", name="A", expected_revision=0),
        group(manager, "create", name="B", expected_revision=0), return_exceptions=True)
    winners = [item for item in results if isinstance(item, dict)]
    errors = [item for item in results if isinstance(item, RemoteError)]
    assert len(winners) == len(errors) == 1
    assert errors[0].code == "group_conflict" and errors[0].details == {"revision": 1}
    assert (await group(manager, "list"))["groups"] == winners[0]["groups"]


async def test_list_in_maintenance_never_writes_or_adopts_an_out_of_band_replacement(manager):
    await group(manager, "create", expected_revision=0, name="A", targets=[device(manager, "lab")])
    document = manager.config.read()
    document["targets"]["lab"]["host"] = "replacement.invalid"
    atomic_json(manager.config.path, document)
    assert manager.prepare_update()["maintenance"]
    writes = manager.store.db.total_changes
    snapshot = await group(manager, "list")
    assert snapshot["members"] == {} and snapshot["revision"] == 1
    assert manager.store.db.total_changes == writes
    with pytest.raises(RemoteError) as blocked:
        await group(manager, "dissolve", group_id=snapshot["groups"][0]["id"], expected_revision=1)
    assert blocked.value.code == "update_in_progress"


async def test_reviewed_upload_still_dispatches_once_after_grouping(files_ui):  # noqa: F811
    client, manager, calls = files_ui
    manager.config.put("password", {"host": "second.invalid"})
    upload = (await (await stage(files_ui)).json())["result"]
    binding = manager.target_check_binding("lab")
    params = intent(manager, direction="upload", remote_path="/tmp/build", upload_id=upload["upload_id"],
                    **{"expected_" + k: v for k, v in binding.items()})
    result = await client.post("/ui/api/admin/device_group.create", json={
        "name": "Lab", "targets": [device(manager, "lab"), device(manager, "password")], "expected_revision": 0
    }, headers=headers(client))
    assert result.status == 200
    created = (await result.json())["result"]
    assert created["members"] == {"lab": created["group_id"], "password": created["group_id"]}
    state = await client.get("/ui/api/admin", headers=headers(client))
    assert (await state.json())["result"]["device_groups"] == await group(manager, "list")
    first = (await (await post(files_ui, "transfers", params)).json())["result"]
    assert (await finished(files_ui, first["operation_id"]))["state"] == "succeeded"
    second = (await (await post(files_ui, "transfers", params)).json())["result"]
    assert first["operation_id"] == second["operation_id"] and len(calls) == 1


async def test_browser_can_observe_groups_during_maintenance_without_audit_writes(files_ui):  # noqa: F811
    client, manager, _ = files_ui
    assert manager.prepare_update()["maintenance"]
    before = manager.store.db.total_changes
    response = await client.post("/ui/api/admin/device_group.list", json={}, headers=headers(client))
    assert response.status == 200
    assert (await response.json())["result"] == {"groups": [], "members": {}, "revision": 0}
    assert manager.store.db.total_changes == before
    rejected = await client.post("/ui/api/admin/device_group.create", json={"name": "Lab", "expected_revision": 0},
                                 headers=headers(client))
    assert (await rejected.json())["error"]["code"] == "update_in_progress"

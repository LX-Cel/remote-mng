"""Local named settings cannot carry a workflow across a change of identity."""
import asyncio
import base64
from contextlib import closing
import io
import json
import sqlite3
import sys
import threading

import pytest

from remote_mng import cli, workflow_cli
from remote_mng.core import Manager
from remote_mng.errors import RemoteError
from test_workflow_places import place
from test_workflow_runner import DEVICE, WORK, definition, manager, step, wait_run  # noqa: F401


async def _save_flow(instance, tmp_path):
    project = tmp_path / "work"
    project.mkdir()
    doc = definition(
        step("build", "local", "echo build", cwd=".", produces="*.tgz",
             argument={"label": "目标", "options": ["A", "B"], "default_option": "A"}),
        step("ship", "transfer", from_role="project", source="{{steps.build.output}}",
             destination_dir="/incoming", needs=["build"]),
        step("unpack", "remote", "tar xf {{steps.ship.output}}", cwd="/incoming", needs=["ship"]),
        step("load", "remote", "./load.sh", cwd="/incoming/app", needs=["unpack"]),
        roles=[WORK, DEVICE],
    )
    doc["version"] = 2
    saved = await instance.dispatch("workflow.save", {"definition": doc})
    for alias, port in (("qa", 22100), ("lab", 22101)):
        await instance.dispatch("target.put", {"name": alias, "config": {"host": "127.0.0.1", "port": port}})
    bound = await instance.dispatch("workflow.bind", {
        "id": saved["id"], "revision": saved["revision"], "bindings": {"board": "qa", "project": str(project)}})
    return {"id": saved["id"], "revision": bound["revision"]}


def _save_args(ref):
    options = {
        "bindings": {"board": "lab"},
        "arguments": {"build": "B"},
        "paths": {"ship": {"destination_dir": "/srv/incoming"}},
        "path_links": [
            {"source": "build.cwd", "target": "build.produces", "suffix": "dist/*.tgz"},
            {"source": "ship.destination_dir", "target": "unpack.cwd", "suffix": ""},
            {"source": "ship.destination_dir", "target": "load.cwd", "suffix": "app"},
        ],
    }
    return {**ref, "name": "Lab", "environment_revision": 0, "run_settings": options, "make_default": True,
            "request_id": "save-lab"}


@pytest.mark.parametrize("before,after", [("qa", "验证板"), ("验证板", "qa")])
async def test_directory_uses_one_snapshot_across_concurrent_rename(manager, tmp_path, monkeypatch, before, after):  # noqa: F811
    await _save_flow(manager, tmp_path)
    call = manager.dispatch

    async def rename(title):
        await call("console.call", {"action": "target.rename", "params": {
            "name": "qa", "display_name": title, "expected_target_generation": manager.lifecycle.current("qa")}})

    await rename(before)
    library = manager.workflows.library
    original = library.list
    waiting, proceed = threading.Event(), threading.Event()

    def paused_directory(*args, **kwargs):
        waiting.set()
        assert proceed.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(library, "list", paused_directory)
    pending = asyncio.create_task(call("workflow.list", {"summary": True}))
    try:
        assert await asyncio.to_thread(waiting.wait, 10)
        await rename(after)
    finally:
        proceed.set()
    card = (await pending)["workflows"][0]
    assert card.get("target_display_names", {}).get("qa", "qa") == before
    assert not {"bindings", "generations"}.intersection(card)
    fresh = (await call("workflow.list", {"summary": True}))["workflows"][0]
    assert fresh.get("target_display_names", {}).get("qa", "qa") == after


async def test_old_environment_workspace_never_becomes_a_device_alias(manager, tmp_path):  # noqa: F811
    ref = await _save_flow(manager, tmp_path)
    await manager.dispatch("workflow.environment-save", _save_args(ref))
    updated = definition(step("check", "remote", "pwd", role="project"), roles=[{**DEVICE, "key": "project"}])
    await manager.dispatch("workflow.save", {**ref, "definition": updated})
    row = (await manager.dispatch("workflow.list", {"summary": True}))["workflows"][0]
    assert row["environments"][0]["stale"] and row["environments"][0]["devices"] == ["lab"]
    # Search the unique workspace suffix even when the checkout prefix alone
    # would exceed the 160-character query limit. Matching is by substring.
    query = str((tmp_path / "work").relative_to(tmp_path.parent))
    assert not (await manager.dispatch("workflow.list", {"summary": True, "query": query}))["total"]


async def test_snapshot_is_local_and_revision_checked(manager, tmp_path):  # noqa: F811
    ref = await _save_flow(manager, tmp_path)
    call = manager.dispatch
    local = {"id": ref["id"]}
    original = await call("workflow.get", local)
    args = _save_args(ref)
    saved, lost = await asyncio.gather(*(call("workflow.environment-save", args) for _ in range(2)))
    assert saved == lost
    eid = saved["environment_id"]
    selected = {**ref, "environment_id": eid}
    assert saved["environment_revision"] == 1 and saved["default_environment_id"] == eid
    assert saved["environments"] == [{"id": eid, "name": "Lab", "revision": ref["revision"], "stale": False}]
    directory = await call("workflow.list", {"query": "LAB", "summary": True})
    assert directory["total"] == 1
    card = directory["workflows"][0]
    assert card["default_environment_id"] == eid
    assert card["environments"] == [{"id": eid, "name": "Lab", "stale": False, "devices": ["lab"]}]
    await call("console.call", {"action": "target.rename", "params": {
        "name": "lab", "display_name": "测试板", "expected_target_generation": manager.lifecycle.current("lab")}})
    directory = await call("workflow.list", {"query": "测试板", "summary": True})
    assert directory["total"] == 1
    renamed = directory["workflows"][0]
    assert "target_display_names" not in renamed
    assert renamed["environments"][0]["target_display_names"] == {"lab": "测试板"}
    assert manager.lifecycle.current("lab") not in str(directory)
    assert "paths" not in str(directory) and "/srv/incoming" not in str(directory)
    assert (await call("workflow.list", {"query": "/srv/incoming", "summary": True}))["total"] == 0
    assert await call("workflow.get", local) == original
    assert not (await call("workflow.runs", local))["total"]
    assert (await call("workflow.run-config", ref))["bindings"]["board"] == "qa"
    plan = await call("workflow.preflight", selected)
    assert plan["run_settings"] == (await call("workflow.environment-resolve", selected))["run_settings"]
    assert plan["run_settings"]["paths"] == {"build": {"cwd": "."}, "ship": {"destination_dir": "/srv/incoming"}}
    assert plan["steps"][0]["action"] == "echo build B"
    assert plan["steps"][0]["produces"] == "dist/*.tgz"
    assert plan["steps"][1]["location"] == "lab"
    assert [s["cwd"] for s in plan["steps"][2:]] == ["/srv/incoming", "/srv/incoming/app"]
    with pytest.raises(RemoteError) as unreviewed:
        await call("workflow.run", {**selected, "request_id": "not-reviewed"})
    assert unreviewed.value.code == "workflow_review_required"
    with pytest.raises(RemoteError) as ambiguous:
        await call("workflow.preflight", {**selected, "run_settings": {}})
    assert ambiguous.value.code == "invalid_params"
    for change, code in (
        ({"name": "Other"}, "request_conflict"),
        ({"name": "原始位置", "request_id": "reserved"}, "invalid_environment_name"),
        ({"request_id": "two"}, "workflow_environment_conflict"),
        ({"request_id": "two", "environment_revision": 1, "name": " lab "}, "workflow_environment_name_exists"),
    ):
        with pytest.raises(RemoteError) as rejected:
            await call("workflow.environment-save", {**args, **change})
        assert rejected.value.code == code
    export = await call("workflow.export", ref)
    new = await call("workflow.import", {"content_b64": export["content_b64"], "sha256": export["sha256"],
                                          "request_id": "import"})
    assert new["definition"] == {**original["definition"], "name": new["name"]} and not new["bindings"]
    assert not (await call("workflow.environments", {"id": new["id"]}))["environments"]
    with pytest.raises(RemoteError) as foreign:
        await call("workflow.environment-resolve", {"id": new["id"], "revision": new["revision"], "environment_id": eid})
    assert foreign.value.code == "workflow_environment_not_found"
    changed = await call("workflow.save", {**ref, "definition": {**original["definition"], "description": "new"}})
    current = {**selected, "revision": changed["revision"]}
    assert (await call("workflow.environments", local))["environments"][0]["stale"]
    with pytest.raises(RemoteError) as stale:
        await call("workflow.environment-resolve", current)
    assert stale.value.code == "workflow_environment_stale"
    with pytest.raises(RemoteError) as outdated:
        await call("workflow.environment-resolve", {**selected, "review_only": True})
    assert outdated.value.code == "workflow_revision_conflict"
    with pytest.raises(RemoteError) as foreign:
        await call("workflow.environment-resolve", {"id": new["id"], "revision": new["revision"],
                                                    "environment_id": eid, "review_only": True})
    assert foreign.value.code == "workflow_environment_not_found"
    review = await call("workflow.environment-resolve", {**current, "review_only": True})
    assert review == {**current, "name": "Lab", "device_display_names": {"board": "测试板"},
                      "review_only": True, "saved_revision": ref["revision"],
                      "stale": True, "can_reuse": True, "run_settings": plan["run_settings"]}
    assert await call("workflow.get", local) == changed
    assert (await call("workflow.environments", local))["environment_revision"] == 1
    assert not (await call("workflow.runs", local))["total"]
    with pytest.raises(RemoteError) as blocked:
        await call("workflow.preflight", current)
    assert blocked.value.code == "workflow_environment_stale"
    for action, fields in (
        ("environment-resolve", {"review_only": "true"}), ("preflight", {}), ("run-config", {}),
        ("run", {"request_id": "no-reuse", "review_token": plan["review_token"]}),
    ):
        with pytest.raises(RemoteError) as rejected:
            await call("workflow." + action, {**current, "review_only": True, **fields})
        assert rejected.value.code == "invalid_params"
    # Only a new, explicit preflight of temporary settings can produce a current review token.
    edited = {"id": ref["id"], "revision": current["revision"], "run_settings": review["run_settings"]}
    assert (await call("workflow.preflight", edited))["review_token"] != plan["review_token"]
    removal = {**current, "environment_revision": 1, "request_id": "remove"}
    deleted = await call("workflow.environment-delete", removal)
    assert deleted == await call("workflow.environment-delete", removal)
    assert not deleted["environments"] and deleted["default_environment_id"] is None
    assert (await call("workflow.environment-save", args))["environments"] == []


@pytest.mark.parametrize("edit", ["command", "argument"])
async def test_stale_settings_readable_but_cannot_reuse_changed_steps(manager, tmp_path, edit):  # noqa: F811
    call = manager.dispatch
    ref = await _save_flow(manager, tmp_path)
    saved = await call("workflow.environment-save", _save_args(ref))
    doc = (await call("workflow.get", {"id": ref["id"]}))["definition"]
    if edit == "command":
        doc["steps"][0]["action"] = "echo different"
    else:
        doc["steps"][0]["argument"]["options"] = ["A"]
    changed = await call("workflow.save", {**ref, "definition": doc})
    review = await call("workflow.environment-resolve", {
        "id": ref["id"], "revision": changed["revision"], "environment_id": saved["environment_id"], "review_only": True})
    assert review["stale"] and not review["can_reuse"]
    assert review["run_settings"]["arguments"] == {"build": "B"}
    assert not (await call("workflow.runs", {"id": ref["id"]}))["total"]


@pytest.mark.parametrize("bundled", [False, True])
async def test_shared_v2_preserves_links_and_options_without_local_settings(manager, tmp_path, bundled):  # noqa: F811
    call = manager.dispatch
    ref = await _save_flow(manager, tmp_path)
    doc = (await call("workflow.get", {"id": ref["id"]}))["definition"]
    doc["path_links"] = _save_args(ref)["run_settings"]["path_links"]
    doc["steps"][0]["produces"] = "dist/*.tgz"
    doc["requires"].append("result.py")
    doc["steps"].append(step("result", "local", script="result.py", needs=["load"]))
    (tmp_path / "work" / "result.py").write_text("print('done')", encoding="utf-8")
    changed = await call("workflow.save", {**ref, "definition": doc})
    ref["revision"] = changed["revision"]
    saved = await call("workflow.environment-save", _save_args(ref))
    package = await call("workflow.export", {**ref, "scripts": doc["requires"] if bundled else []})
    raw = base64.b64decode(package["content_b64"], validate=True)
    assert raw.startswith(b"PK") == bundled
    assert b"/srv/incoming" not in raw and saved["environment_id"].encode() not in raw
    assert b'"Lab"' not in raw and str(tmp_path).encode() not in raw
    shared = {"content_b64": package["content_b64"]}
    preview = await call("workflow.import-preview", shared)
    assert preview["definition"] == doc and bool(preview["scripts"]) == bundled
    copy = await call("workflow.import", {**shared, "sha256": package["sha256"], "request_id": "import"})
    assert copy["bindings"] == {} and copy["definition"]["path_links"] == doc["path_links"]
    assert copy["definition"]["steps"][0]["argument"]["default_option"] == "A"
    assert (await call("workflow.environments", {"id": copy["id"]}))["environments"] == []
    # A receiver rebinding to a different board can change one root.
    plan = await call("workflow.preflight", {
        "id": copy["id"], "revision": copy["revision"],
        "run_settings": {"bindings": {"board": "qa", "project": str(tmp_path / "work")},
                         "paths": {"ship": {"destination_dir": "/receiver"}}}})
    assert plan["steps"][0]["action"] == "echo build A"
    assert plan["steps"][3]["cwd"] == "/receiver/app"


async def test_saved_identities_rechecked_before_dispatch(manager, tmp_path):  # noqa: F811
    ref = await _save_flow(manager, tmp_path)
    call = manager.dispatch
    args = _save_args(ref)
    saved = await call("workflow.environment-save", args)
    selected = {**ref, "environment_id": saved["environment_id"]}
    preview = await call("workflow.preflight", selected)
    await call("target.put", {"name": "lab", "config": {"host": "127.0.0.1", "port": 22101, "connect_timeout": 42}})
    review = await call("workflow.environment-resolve", {**selected, "review_only": True})
    assert not review["stale"] and not review["can_reuse"]
    assert review["run_settings"] == preview["run_settings"]
    for action, fields in (
        ("environment-resolve", {}), ("preflight", {}), ("run-config", {}),
        ("environment-default", {"environment_revision": 1, "request_id": "choose"}),
        ("run", {"request_id": "changed", "review_token": preview["review_token"]}),
    ):
        with pytest.raises(RemoteError) as drift:
            await call("workflow." + action, {**selected, **fields})
        assert drift.value.code == "target_binding_changed"
    assert await call("workflow.environment-save", args) == saved
    assert (await call("workflow.runs", {"id": ref["id"]}))["total"] == 0

    other = await call("workflow.environment-save", {**args, "name": "new", "request_id": "new",
                                                     "environment_revision": 1})
    selected["environment_id"] = other["environment_id"]
    (tmp_path / "work").rename(tmp_path / "old")
    (tmp_path / "work").mkdir()
    with pytest.raises(RemoteError) as moved:
        await call("workflow.environment-resolve", selected)
    assert moved.value.code == "workflow_environment_stale"
    assert not (await call("workflow.environment-resolve", {**selected, "review_only": True}))["can_reuse"]


async def test_alias_change_and_deletion_after_review_do_not_dispatch(manager, tmp_path):  # noqa: F811
    call = manager.dispatch
    ref = await _save_flow(manager, tmp_path)
    args = _save_args(ref)
    saved = await call("workflow.environment-save", args)
    selected = {**ref, "environment_id": saved["environment_id"]}
    plan = await call("workflow.preflight", selected)
    start = {**selected, "request_id": "ship", "review_token": plan["review_token"]}
    await call("target.put", {"name": "lab", "config": {"host": "127.0.0.2", "port": 22101}})
    assert manager.lifecycle.current("lab") != plan["run_settings"]["expected_target_generations"]["board"]
    await call("console.call", {"action": "target.rename", "params": {
        "name": "lab", "display_name": "新验证板", "expected_target_generation": manager.lifecycle.current("lab")}})
    assert not (await call("workflow.list", {"summary": True, "query": "新验证板"}))["total"]
    stale = (await call("workflow.list", {"summary": True}))["workflows"][0]["environments"][0]
    assert stale["devices"] == ["lab"] and "target_display_names" not in stale
    assert not (await call("workflow.environment-resolve", {**selected, "review_only": True}))["can_reuse"]
    for action, params in (
        ("run", start),
        ("environment-save", {**args, "environment_revision": 1, "request_id": "stale",
                              "run_settings": plan["run_settings"]}),
    ):
        with pytest.raises(RemoteError) as moved:
            await call("workflow." + action, params)
        assert moved.value.code == "target_binding_changed"
    await call("workflow.environment-delete", {**selected, "request_id": "delete-env", "environment_revision": 1})
    with pytest.raises(RemoteError) as missing:
        await call("workflow.run", start)
    assert missing.value.code == "workflow_environment_not_found"
    assert missing.value.details["business_input"] == "not_sent"
    assert (await call("workflow.runs", {"id": ref["id"]}))["total"] == 0


async def test_flow_deletion_removes_only_its_own_environments(manager, tmp_path):  # noqa: F811
    call = manager.dispatch
    ref = await _save_flow(manager, tmp_path)
    await call("workflow.environment-save", _save_args(ref))
    doc = definition(step("note", "report", "ok"), roles=[WORK])
    doc["name"] = "other"
    second = await call("workflow.save", {"definition": doc})
    other = {"id": second["id"], "revision": second["revision"]}
    kept = await call("workflow.environment-save", {
        **other, "run_settings": {"bindings": {"project": str(tmp_path)}}, "name": "Lab",
        "environment_revision": 0, "make_default": True, "request_id": "keep"})
    removal = {**ref, "request_id": "remove-workflow"}
    assert await call("workflow.delete", removal) == await call("workflow.delete", removal)
    assert (await call("workflow.environments", {"id": second["id"]}))["default_environment_id"] == kept["environment_id"]
    for table in ("workflow_environments", "workflow_environment_lists"):
        assert [tuple(r) for r in manager.store.db.execute(f"SELECT workflow_id FROM {table}")] == [(second["id"],)]


async def test_persistence_and_legacy_delete(tmp_path):
    home = tmp_path / "home"
    instance = Manager(home)
    try:
        ref = await _save_flow(instance, tmp_path)
        saved = await instance.dispatch("workflow.environment-save", _save_args(ref))
    finally:
        await instance.close()
    instance = Manager(home)
    try:
        resolved = await instance.dispatch("workflow.environment-resolve", {**ref, "environment_id": saved["environment_id"]})
        assert resolved["run_settings"]["bindings"]["board"] == "lab"
    finally:
        await instance.close()
    # A rolled-back manager may use a SQLite connection with foreign keys disabled.
    with closing(sqlite3.connect(home / "state.sqlite3")) as db, db:
        db.execute("DELETE FROM workflow_library WHERE id=?", (ref["id"],))
        assert db.execute("SELECT count(*) FROM workflow_environments").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM workflow_environment_lists").fetchone()[0] == 0


async def test_stdin_settings_and_invalid_options(manager, tmp_path, monkeypatch):  # noqa: F811
    ref = await _save_flow(manager, tmp_path)
    parser = cli.build_parser()

    class Local:
        call = manager.dispatch

    async def preflight(source, *extra):
        monkeypatch.setattr(sys, "stdin", io.StringIO(source))
        args = parser.parse_args(["workflow", "preflight", ref["id"], "--revision", str(ref["revision"]),
                                  "--settings", "-", *extra])
        return await workflow_cli.dispatch(Local(), args)

    settings = json.dumps(_save_args(ref)["run_settings"])
    assert (await preflight(settings))["steps"][1]["location"] == "lab"
    for bad in ("null", "[]", "bad", '{"bindings": {}, "bindings": {}}', '{"password": true}'):
        with pytest.raises(RemoteError):
            await preflight(bad)
    with pytest.raises(RemoteError):
        await preflight(settings, "--binding", "board=qa")


async def test_existing_cli_options_use_explicit_bindings_even_with_console_default(manager, tmp_path):  # noqa: F811
    ref = await _save_flow(manager, tmp_path)
    await manager.dispatch("workflow.environment-save", _save_args(ref))
    parser = cli.build_parser()

    class Local:
        call = manager.dispatch

    async def command(action, *flags):
        args = parser.parse_args(["workflow", action, ref["id"], "--revision", str(ref["revision"]), *flags])
        return await workflow_cli.dispatch(Local(), args)

    original = await command("preflight")
    assert original["steps"][1]["location"] == "qa" and original["steps"][0]["action"] == "echo build A"
    generation = manager.lifecycle.current("lab")
    flags = ["--binding", "board=lab", "--expected-generation", f"board={generation}",
             "--path", "ship.destination_dir=/files", "--path", "unpack.cwd=/shell",
             "--path", "load.cwd=/shell/app"]
    assert not (await command("run-config", *flags))["missing_paths"]
    plan = await command("preflight", *flags)
    assert [s["cwd"] for s in plan["steps"][2:]] == ["/shell", "/shell/app"]
    assert plan["steps"][1]["destination_dir"] == "/files"
    assert plan["steps"][0]["action"] == "echo build A"
    assert plan["steps"][1]["location"] == "lab"
    with pytest.raises(RemoteError) as rejected:
        await command("run", *flags, "--request-id", "wrong-token", "--review-token", original["review_token"])
    assert rejected.value.code == "workflow_review_changed"
    assert (await manager.dispatch("workflow.runs", {"id": ref["id"]}))["total"] == 0


async def test_argument_is_materialized_once_for_diagnostics_retries_and_comparison(tmp_path):
    home = tmp_path / "home"
    instance = Manager(home)
    failed = False

    def command(text):
        nonlocal failed
        if text == "./load.sh debug" and not failed:
            failed = True
            return 4
        return 0

    try:
        async with place(instance, "board", tmp_path / "lab", command) as sent:
            call = instance.dispatch
            doc = definition(step("load", "remote", "./load.sh", argument={
                "label": "模式", "options": ["debug", "release"], "default_option": "release"
            }), roles=[DEVICE])
            doc["version"] = 2
            saved = await call("workflow.save", {"definition": doc})
            bound = await call("workflow.bind", {"id": saved["id"], "revision": saved["revision"],
                                                 "bindings": {"board": "board"}})
            ref = {"id": bound["id"], "revision": bound["revision"]}
            baseline = await call("workflow.run", {**ref, "request_id": "baseline"})
            assert (await wait_run(instance.workflows.runner, baseline["id"]))["state"] == "succeeded"
            settings = {"arguments": {"load": "debug"}}
            selected = await call("workflow.environment-save", {**ref, "run_settings": settings, "name": "调试",
                                                                 "environment_revision": 0, "request_id": "save"})
            params = {**ref, "environment_id": selected["environment_id"]}
            preview = await call("workflow.preflight", params)
            launch = await call("workflow.run", {**params, "request_id": "debug", "review_token": preview["review_token"]})
            result = await wait_run(instance.workflows.runner, launch["id"])
            assert result["state"] == "failed" and sent == ["./load.sh release", "./load.sh debug"]
            assert result["steps"][0]["diagnostic"]["command"] == preview["steps"][0]["action"] == sent[-1]
            assert result["run_settings"]["arguments"] == settings["arguments"]
            # The previous runner only understands 'action' when resuming an old receipt.
            _, archive, _ = instance.workflows.runner._record(launch["id"])
            (frozen,) = archive["definition"]["steps"]
            assert frozen["action"] == "./load.sh debug" and "argument" not in frozen
            await instance.close()
            instance = Manager(home)
            retry = {"run_id": launch["id"], "step_id": "load",
                     "expected_request_id": result["retryable_step"]["request_id"]}
            await instance.dispatch("workflow.retry", retry)
            done = await wait_run(instance.workflows.runner, launch["id"])
            assert done["state"] == "succeeded"
            assert sent == ["./load.sh release", "./load.sh debug", "./load.sh debug"]
            report = await instance.dispatch("workbench.report", {"run_id": launch["id"], "baseline": baseline["id"]})
            assert {"id": "load", "field": "action", "changed": True} in report["changes"]
            assert (await instance.dispatch("workflow.get", {"id": saved["id"]}))["definition"] == doc
    finally:
        await instance.close()

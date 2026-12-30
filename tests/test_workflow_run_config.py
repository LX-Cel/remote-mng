"""Regression coverage for isolated settings and reviewed receipts."""

import asyncio
import hashlib

import pytest

from remote_mng.errors import RemoteError
from test_transports import ssh_target  # noqa: F401
from test_workflow_runner import DEVICE, WORK, definition, manager, step, wait_run  # noqa: F401


async def test_run_settings_pin_route_and_paths_without_rebinding(manager, tmp_path, ssh_target):  # noqa: F811
    connection, remote = ssh_target
    manager.config.put("qa", connection)
    manager.config.put("release", connection)
    project = tmp_path / "checkout"
    project.mkdir()
    package = b"this run's package"
    (project / "package.tar").write_bytes(package)
    for name in ("incoming", "release", "staging"):
        (remote / name).mkdir()
    doc = definition(
        step("ship", "transfer", from_role="project", source="package.tar", destination_dir="/incoming"),
        step("receipt", "report", "received {{steps.ship.output}}", needs=["ship"]),
        roles=[WORK, DEVICE],
    )
    doc["version"] = 2
    doc["steps"][0]["label"] = "package.tar → /incoming"
    call = manager.dispatch
    saved = await call("workflow.save", {"definition": doc})
    bound = await call("workflow.bind", {
        "id": saved["id"], "revision": saved["revision"], "bindings": {"project": str(project), "board": "qa"},
    })
    base = {"id": saved["id"], "revision": bound["revision"]}
    runner = manager.workflows.runner

    default = await call("workflow.run", {**base, "request_id": "default"})
    default = await wait_run(runner, default["id"])
    assert default["state"] == "succeeded", default["steps"]
    assert default["bindings"]["board"] == "qa"
    assert default["steps"][1]["output"] == "received /incoming/package.tar"

    for key, label in (("qa", "调试板"), ("release", "发布板")):
        await call("console.call", {"action": "target.rename", "params": {
            "name": key, "display_name": label, "expected_target_generation": manager.lifecycle.current(key)}})
    assert (await call("workflow.run-config", base))["device_display_names"] == {"board": "调试板"}
    change = {"bindings": {"board": "release"}}
    incomplete = await call("workflow.run-config", {**base, "run_settings": change})
    assert incomplete["bindings"]["board"] == "release"
    assert incomplete["device_display_names"] == {"board": "发布板"}
    assert [(row["step_id"], row["field"], row["value"]) for row in incomplete["missing_paths"]] == [
        ("ship", "destination_dir", None),
    ]
    with pytest.raises(RemoteError) as missing:
        await call("workflow.preflight", {**base, "run_settings": change})
    assert missing.value.code == "workflow_run_paths_required"

    override = {**change, "paths": {"ship": {"destination_dir": "/release"}}}
    preview = await call("workflow.preflight", {**base, "run_settings": override})
    assert preview["steps"][0]["location"] == "release"
    assert preview["steps"][0]["destination_dir"] == "/release"
    assert preview["steps"][0]["label"] == "package.tar → /release"
    with pytest.raises(RemoteError) as unreviewed:
        await call("workflow.run", {**base, "request_id": "temporary", "run_settings": override})
    assert unreviewed.value.code == "workflow_review_required"
    altered = {**change, "paths": {"ship": {"destination_dir": "/staging"}}}
    with pytest.raises(RemoteError) as changed:
        await call("workflow.run", {**base, "request_id": "temporary", "run_settings": altered,
                                    "review_token": preview["review_token"]})
    assert changed.value.code == "workflow_review_changed"

    start = {**base, "request_id": "temporary", "run_settings": preview["run_settings"],
             "review_token": preview["review_token"]}
    temporary, duplicate = await asyncio.gather(call("workflow.run", start), call("workflow.run", start))
    assert duplicate["id"] == temporary["id"]
    temporary = await wait_run(runner, temporary["id"])
    assert temporary["state"] == "succeeded", temporary["steps"]
    assert temporary["bindings"]["board"] == "release"
    assert temporary["definition"]["steps"][0]["label"] == "package.tar → /release"
    assert temporary["run_settings"]["paths"] == preview["run_settings"]["paths"]
    assert temporary["steps"][1]["output"] == "received /release/package.tar"
    digest = hashlib.sha256(package).hexdigest()
    assert temporary["steps"][0]["evidence"]["sha256"] == default["steps"][0]["evidence"]["sha256"] == digest
    assert (remote / "release" / "package.tar").read_bytes() == (remote / "incoming" / "package.tar").read_bytes() == package
    assert (await call("workflow.run", start))["id"] == temporary["id"]
    with pytest.raises(RemoteError) as conflict:
        await call("workflow.run", {**start, "run_settings": altered})
    assert conflict.value.code == "request_conflict"

    flows = await call("workflow.get", {"id": saved["id"]})
    assert (flows["definition"], flows["bindings"], flows["revision"]) == (doc, bound["bindings"], bound["revision"])
    history = (await call("workflow.runs", {"id": saved["id"]}))["runs"]
    assert [row["bindings"]["board"] for row in history] == ["release", "qa"]
    remembered = await call("workflow.preflight", {**base, "run_settings": change})
    assert remembered["steps"][0]["destination_dir"] == "/release"
    staging = await call("workflow.preflight", {**base, "run_settings": altered})
    other = await call("workflow.run", {**base, "request_id": "staging", "run_settings": altered,
                                        "review_token": staging["review_token"]})
    assert (await wait_run(runner, other["id"]))["state"] == "succeeded"
    with pytest.raises(RemoteError) as ambiguous:
        await call("workflow.preflight", {**base, "run_settings": change})
    assert ambiguous.value.code == "workflow_run_paths_required"


async def test_launch_checks_device_configuration_reviewed_at_preflight(manager, tmp_path):  # noqa: F811
    connection = {"protocol": "ssh", "host": "127.0.0.1", "port": 22022, "username": "lab"}
    manager.config.put("qa", connection)
    manager.config.put("release", connection)
    call = manager.dispatch
    doc = definition(step("start", "remote", "echo ok", cwd="/work"), roles=[DEVICE])
    record = await call("workflow.save", {"definition": doc})
    bound = await call("workflow.bind", {"id": record["id"], "revision": record["revision"], "bindings": {"board": "qa"}})
    args = {"id": record["id"], "revision": bound["revision"],
            "run_settings": {"bindings": {"board": "release"}, "paths": {"start": {"cwd": "/other"}}}}
    preview = await call("workflow.preflight", args)
    manager.config.put("release", {**connection, "connect_timeout": 42})
    with pytest.raises(RemoteError) as stale:
        await call("workflow.run", {**args, "request_id": "stale", "review_token": preview["review_token"]})
    assert stale.value.code == "workflow_review_changed"
    assert (await call("workflow.runs", {"id": record["id"]}))["runs"] == []

"""End-to-end interactive test journeys against real loopback BMC protocols."""
import asyncio
import base64
import json
from types import SimpleNamespace
import zipfile

import pytest
import pytest_asyncio

from remote_mng.config import atomic_json
from remote_mng.core import Manager, REQUEST_SOURCE
from remote_mng.errors import RemoteError
from remote_mng.testing_simulator import CTPSimulator
from remote_mng import testing_export


@pytest_asyncio.fixture
async def lab(tmp_path):
    simulator = await CTPSimulator(tmp_path / "simulator").start()
    home = tmp_path / "home"
    home.mkdir()
    atomic_json(home / "config.json", simulator.document())
    manager = Manager(home)
    try:
        yield manager, simulator, home
    finally:
        await manager.close()
        await simulator.close()


async def wait_for(manager, id, states={"completed", "needs_attention", "cancelled"}, timeout=8):
    async with asyncio.timeout(timeout):
        while True:
            run = await manager.dispatch("test.get", {"id": id})
            if run["state"] in states:
                return run
            await asyncio.sleep(0.01)


async def submit(manager, request, *, target="sim-ssh", **params):
    return await manager.dispatch("test.run", {"target": target, "test": "sim-prbs",
                                               "parameters": {"duration": 0.08, **params}, "request_id": request})


@pytest.mark.parametrize("target", ["sim-ssh", "sim-telnet"])
async def test_long_test_is_independent_of_caller_and_preserves_evidence(lab, target):
    manager, simulator, _ = lab
    run = await submit(manager, "once", target=target, duration=0.2)
    same = await submit(manager, "once", target=target, duration=0.2)
    assert same["id"] == run["id"]
    result = await wait_for(manager, run["id"])
    assert result["state"] == "completed", result
    assert result["verdict"] == "pass"
    assert simulator.starts.count(run["id"]) == 1
    assert result["evidence"] and not result["log_incomplete"]
    logs = await manager.dispatch("test.logs", {"id": run["id"]})
    assert "中文 🧪" in logs["data"] and "\x1b" not in logs["data"]
    token = REQUEST_SOURCE.set("developer_console")
    try:
        raw = await manager.dispatch("test.logs", {"id": run["id"], "stream": "raw"})
    finally:
        REQUEST_SOURCE.reset(token)
    assert b"\x1b[?2004h" in base64.b64decode(raw["data_base64"])
    assert result["raw_capture"]["source"] == "terminal_application_bytes"
    with pytest.raises(RemoteError):
        await submit(manager, "once", target=target, duration=0.3)


async def test_raw_export_requires_local_confirmation_and_never_exposes_raw_rpc(lab, monkeypatch):
    manager, simulator, home = lab
    run = await submit(manager, "export-once")
    run_id = run["id"]
    await wait_for(manager, run_id)
    path = home / "raw.zip"
    client = SimpleNamespace(call=manager.dispatch, home=home, caller={"kind": "agent"})
    terminal = SimpleNamespace(isatty=lambda: True, write=lambda _: None, readline=lambda: run_id)
    monkeypatch.setattr(testing_export, "sys", SimpleNamespace(stdin=terminal, stdout=terminal, stderr=terminal))
    for kind, reply in [("agent", run_id), ("cli", "no")]:
        client.caller["kind"] = kind
        terminal.readline = lambda: reply
        with pytest.raises(RemoteError, match="(interactive|confirmed)"):
            await testing_export.export_evidence(client, run_id, path, include_raw=True, as_json=False)
        assert not path.exists()
    terminal.readline = lambda: run_id
    receipt = await testing_export.export_evidence(client, run_id, path, include_raw=True, as_json=False)
    assert receipt["export"]["includes_raw"]
    with zipfile.ZipFile(path) as archive:
        assert b"\x1b[?2004h" in archive.read("raw.bin")
    with pytest.raises(RemoteError) as denied:
        await manager.dispatch("test.logs", {"id": run_id, "stream": "raw"})
    assert denied.value.code == "raw_access_denied"
    assert simulator.starts.count(run_id) == 1


async def test_preflight_resolves_only_unambiguous_test_without_running_or_changing_locks(lab):
    manager, simulator, _ = lab
    with pytest.raises(RemoteError) as problem:
        await manager.dispatch("test.preflight", {})
    assert problem.value.code == "test_selection_required"
    assert problem.value.details["targets"] == ["sim-ssh", "sim-telnet"]
    plan = await manager.dispatch("test.preflight", {"target": "sim-ssh"})
    assert plan["test"] == "sim-prbs" and plan["ready"]
    assert "resource:sim-board" in plan["resources"]
    assert simulator.commands == []
    with pytest.raises(RemoteError):
        await manager.dispatch("test.run", {"request_id": "no-target"})
    assert (await manager.dispatch("test.list", {}))["runs"] == []


async def test_workflow_device_choices_are_shared_across_clients_and_respect_managed_aliases(lab):
    manager, simulator, _ = lab
    call = manager.dispatch
    for name, cfg in (
        ("same-endpoint", manager.config.target("sim-ssh")),
        ("files", {"host": "files.invalid", "allowed_actions": ["transfer"]}),
        ("runner", {"host": "runner.invalid", "allowed_actions": ["exec"]}),
        ("menu", {"host": "menu.invalid", "port": 2222, "login_steps": [{"expect": "menu:"}],
                  "allowed_actions": ["transfer"]}),
    ):
        await call("target.put", {"name": name, "config": cfg})
    expected = {"sim-ssh": ["download", "test"], "sim-telnet": ["test"], "same-endpoint": ["download"],
                "files": ["download", "upload"], "runner": ["exec"], "menu": []}
    rows = await call("target.list", {"with_identity": True})
    admin = await manager.console.administration.state()
    for listing in (rows, admin["targets"]):
        assert {item["name"]: item["workflow_actions"] for item in listing} == expected
    for name, actions in expected.items():
        item = await call("console.call", {"action": "target.get", "params": {"name": name}})
        assert item["workflow_actions"] == actions
    assert not simulator.commands


async def test_task_choices_bind_only_to_the_requested_tests(lab):
    manager, simulator, _ = lab
    config = manager.config.read()
    tests = config["testing"]["definitions"]
    tests["prbs-b"] = {**tests["sim-prbs"], "allowed_targets": ["sim-telnet"]}
    tests["sim-prbs"]["allowed_targets"] = ["sim-ssh"]
    tests["off"] = {**tests["sim-prbs"], "enabled": False}
    atomic_json(manager.config.path, config)
    expected = {"sim-ssh": ["sim-prbs"], "sim-telnet": ["prbs-b"]}
    choices = await manager.dispatch("target.list", {"with_identity": True})
    admin = await manager.console.administration.state()
    for listing in (choices, admin["targets"]):
        assert {item["name"]: item["runnable_tests"] for item in listing} == expected
    for name in expected:
        item = await manager.console.call("target.get", {"name": name})
        assert item["runnable_tests"] == expected[name]
    assert not simulator.commands


async def test_only_runnable_pairs_drive_all_entry_points_without_device_access(lab):
    manager, simulator, _ = lab
    full = manager.config.read()
    rules = full["testing"]["definitions"]
    rule = rules["sim-prbs"]
    rule["allowed_targets"].append("sim-ssh")  # Repeating a grant is still one choice.
    rules.update({"unreviewed": {**rule, "validation": "unverified"},
                  "unsafe": {**rule, "risk": "high"}, "disabled": {**rule, "enabled": False}})
    full["targets"]["sim-telnet"]["allowed_actions"] = ["check"]
    atomic_json(manager.config.path, full)
    call = manager.dispatch
    local = await call("test.config.get", {})
    assert local["runnable_targets"] == {"sim-prbs": ["sim-ssh"], "unreviewed": [], "unsafe": [], "disabled": []}
    catalog = await call("test.catalog", {})
    assert {t["name"]: t["runnable_targets"] for t in catalog["tests"]} == local["runnable_targets"]
    assert [t for t in catalog["tests"] if t["name"] == "sim-prbs"][0]["allowed_targets"] == rule["allowed_targets"]
    for name in ("sim-ssh", "sim-telnet"):
        item = await call("console.call", {"action": "target.get", "params": {"name": name}})
        assert item["has_runnable_tests"] is (name == "sim-ssh")
    plan = await call("test.preflight", {})
    assert plan["target"] == "sim-ssh" and plan["test"] == "sim-prbs"
    explicit = await call("test.preflight", {"target": "sim-ssh", "test": "unsafe"})
    assert not explicit["ready"] and "high_risk_not_supported" in explicit["blockers"]
    full["targets"]["sim-ssh"]["host"] = "never-connect.invalid"
    atomic_json(manager.config.path, full)
    with pytest.raises(RemoteError) as problem:
        await call("test.preflight", {})
    assert problem.value.code == "test_selection_required" and not problem.value.details["targets"]
    assert not simulator.commands


async def test_test_catalog_and_history_use_generation_bound_display_names(lab):
    manager, simulator, _ = lab
    before = await manager.dispatch("test.preflight", {"target": "sim-ssh"})
    run = await submit(manager, "renamed")
    await wait_for(manager, run["id"])
    generation = manager.lifecycle.current("sim-ssh")

    async def rename(title):
        await manager.dispatch("console.call", {"action": "target.rename", "params": {
            "name": "sim-ssh", "display_name": title, "expected_target_generation": generation}})

    await rename("验证板 Alpha")
    catalog = await manager.dispatch("test.catalog", {"target": "sim-ssh"})
    assert catalog["devices"][0]["display_name"] == "验证板 Alpha"
    assert catalog["devices"][0]["target"] == "sim-ssh"
    after = await manager.dispatch("test.preflight", {"target": "sim-ssh"})
    assert (before["revision"], before["binding_revision"]) == (after["revision"], after["binding_revision"])
    page = await manager.dispatch("test.list", {"query": "板 aLPHA"})
    assert [r["id"] for r in page["runs"]] == [run["id"]]
    assert page["runs"][0]["target_display_name"] == "验证板 Alpha"
    await rename("另一名称")
    assert (await manager.dispatch("test.list", {"query": "板 aLPHA"}))["runs"] == []
    assert (await manager.dispatch("test.get", {"id": run["id"]}))["target_display_name"] == "另一名称"
    assert simulator.starts == [run["id"]]


async def test_shared_resource_serializes_two_connections(lab):
    manager, simulator, _ = lab
    first = await submit(manager, "a", duration=0.2)
    second = await submit(manager, "b", target="sim-telnet", duration=0.03, outcome="fail")
    await wait_for(manager, first["id"])
    last = await wait_for(manager, second["id"])
    assert last["verdict"] == "fail", json.dumps(last, ensure_ascii=False)
    assert simulator.starts == [first["id"], second["id"]]
    assert not last["resource_held"]


async def test_async_device_which_only_reports_via_status_is_polled(lab):
    manager, simulator, _ = lab
    document = manager.config.read()
    document["testing"]["definitions"]["sim-prbs"]["poll_interval_seconds"] = 0.05
    atomic_json(manager.config.path, document)
    run = await submit(manager, "status-only", outcome="query", duration=0.14)
    result = await wait_for(manager, run["id"])
    assert result["verdict"] == "pass", result
    assert simulator.starts == [run["id"]]
    assert any(command == f"STATUS {run['id']}" for command in simulator.commands)


async def test_timeout_holds_queue_until_explicit_resolution(lab):
    manager, simulator, _ = lab
    doc = manager.config.read()
    doc["testing"]["definitions"]["sim-prbs"]["timeout_seconds"] = 0.1
    atomic_json(manager.config.path, doc)
    first = await submit(manager, "silent", duration=0.2, outcome="silent")
    second = await submit(manager, "after-silent", target="sim-telnet")
    result = await wait_for(manager, first["id"])
    assert result["state"] == "needs_attention" and result["verdict"] == "unknown", result
    assert result["resource_held"]
    await asyncio.sleep(0.12)
    assert second["id"] not in simulator.starts
    assert (await manager.dispatch("test.get", {"id": second["id"]}))["state"] == "queued"
    await manager.dispatch("test.cancel", {"id": second["id"], "request_id": "cancel-queued"})
    token = REQUEST_SOURCE.set("developer_console")
    try:
        resolved = await manager.dispatch("test.resolve", {"id": first["id"], "note": "Simulator inspected; retain unknown verdict", "confirm": True})
    finally:
        REQUEST_SOURCE.reset(token)
    assert resolved["verdict"] == "unknown" and not resolved["resource_held"]


async def test_disconnect_reconciles_existing_id_without_replaying_ti(lab):
    manager, simulator, _ = lab
    run = await submit(manager, "disconnect", outcome="drop", duration=0.06)
    unknown = await wait_for(manager, run["id"])
    assert unknown["verdict"] == "unknown", unknown
    assert unknown["resource_held"]
    await asyncio.sleep(0.15)
    await manager.dispatch("test.reconcile", {"id": run["id"]})
    recovered = await wait_for(manager, run["id"], {"completed"})
    assert recovered["verdict"] == "pass"
    assert simulator.starts == [run["id"]]
    assert any(command == f"STATUS {run['id']}" for command in simulator.commands)


async def test_restart_keeps_history_and_no_automatic_replay(tmp_path):
    sim = await CTPSimulator(tmp_path / "server").start()
    home = tmp_path / "home"
    home.mkdir()
    atomic_json(home / "config.json", sim.document())
    first = Manager(home)
    second = None
    try:
        run = await submit(first, "restart-proof", duration=0.25)
        async with asyncio.timeout(5):
            while not sim.starts:
                await asyncio.sleep(0.01)
        await first.close()
        second = Manager(home)
        historic = await second.dispatch("test.get", {"id": run["id"]})
        assert historic["state"] == "needs_attention" and historic["resource_held"]
        again = await submit(second, "restart-proof", duration=0.25)
        assert again["id"] == run["id"]
        await asyncio.sleep(0.3)
        assert sim.starts == [run["id"]]
        await second.dispatch("test.reconcile", {"id": run["id"]})
        recovered = await wait_for(second, run["id"], {"completed"})
        assert recovered["verdict"] == "pass"
    finally:
        if second:
            await second.close()
        elif not first.closing:
            await first.close()
        await sim.close()


async def test_managed_mode_blocks_bypass_and_reports_actual_test_result(lab):
    manager, _, _ = lab
    for method, params in [
        ("exec.start", {"target": "sim-ssh", "command": "TI arbitrary"}),
        ("job.install", {"target": "sim-ssh"}),
        ("job.start", {"target": "sim-ssh", "command": "TI arbitrary"}),
        ("session.open", {"target": "sim-ssh"}),
    ]:
        with pytest.raises(RemoteError):
            await manager.dispatch(method, params)
    run = await submit(manager, "failure-report", outcome="fail")
    result = await wait_for(manager, run["id"])
    assert result["verdict"] == "fail", result
    report = await manager.dispatch("test.report", {"id": run["id"], "format": "junit"})
    assert "failure" in json.dumps(report) and run["id"] in json.dumps(report)

"""Public workflow receipts stay informative and safe across loss, revision and restart."""
import asyncio
import os
import shlex
import sys

import pytest

from remote_mng.config import atomic_json
from remote_mng.errors import RemoteError
from remote_mng.workflow_diagnostics import step_diagnostic
from test_workflow_places import DEV, LAB, place
from test_workflow_runner import WORK, definition, manager, step, wait_run  # noqa: F401


async def bind_and_run(instance, doc, bindings):
    call = instance.workflows.call
    saved = await call("save", {"definition": doc})
    bound = await call("bind", {"id": saved["id"], "revision": saved["revision"], "bindings": bindings})
    run = await call("run", {"id": saved["id"], "revision": bound["revision"], "request_id": "single-run"})
    return await wait_run(instance.workflows.runner, run["id"])


async def test_first_error_survives_long_stderr_and_revisions(manager, tmp_path):  # noqa: F811
    tool = tmp_path / "compile.py"
    tool.write_text("import sys\nprint('fatal: SDK missing', file=sys.stderr)\n"
                    "print('progress detail\\n' * 700, file=sys.stderr)\n"
                    "print('Command line 1 failed (exit 23). [rmg:fake]', file=sys.stderr)\nsys.exit(23)\n")
    python = ("& '" + sys.executable.replace("'", "''") + "'") if os.name == "nt" else shlex.quote(sys.executable)
    command = python + " compile.py"
    doc = definition(step("compile", "local", "echo started\n" + command + "\necho unreachable", command_mode="checked"),
                     step("deploy", "report", "deploy", needs=["compile"]), roles=[WORK])
    run = await bind_and_run(manager, doc, {"project": str(tmp_path)})
    runner = manager.workflows.runner
    issue = run["steps"][0]["diagnostic"]
    assert run["state"] == "failed" and issue["line_number"] == 2 and issue["command"] == command
    assert issue["exit_code"] == 23 and issue["field"] == "action"
    assert issue["reason"] == issue["excerpt"] == "fatal: SDK missing"
    assert issue["location"] == issue["cwd"] == str(tmp_path)
    assert issue["stderr_truncated"] and not issue["stdout_truncated"]
    assert issue["stream_sizes"]["stderr"] > 8192 and issue["stream_starts"]["stderr"] == 0
    operation = issue["logs"][0]["id"]
    assert manager.store.read(operation, "stderr", 0, 128)["data"].startswith(issue["excerpt"])
    assert run["skipped_steps"] == [{"id": "deploy", "label": "deploy", "step_number": 2}]
    assert runner.list(run["workflow_id"])["runs"][0]["issue"]["reason"] == issue["reason"]
    request = run["retryable_step"]["request_id"]

    # Read a legacy run which kept only the clipped tail and command exit code.
    raw, _, _ = runner._record(run["id"])
    raw["steps"][0].pop("diagnostic")
    evidence = raw["steps"][0]["evidence"]
    for key in ("stream_sizes", "stream_starts", "failed_line", "log_excerpt", "stderr_truncated"):
        evidence.pop(key)
    runner._save(raw)
    restored = runner.get(run["id"])["steps"][0]["diagnostic"]
    assert "line_number" not in restored and restored["reason"] == issue["reason"]
    assert runner.list(run["workflow_id"])["runs"][0]["issue"]["reason"] == issue["reason"]

    await manager.workflows.call("save", {"id": run["workflow_id"], "revision": run["revision"],
                                         "definition": {**doc, "description": "different revision"}})
    stale = runner.request_get(run["workflow_id"], run["request_id"])
    assert stale["revision_changed"] and "retryable_step" not in stale
    with pytest.raises(RemoteError, match="已修改"):
        await runner.retry(run["id"], "compile", request)
    assert len(manager.store.list("workflow_local")) == 1


async def test_silent_exit_and_directory_change(manager, tmp_path):  # noqa: F811
    project = tmp_path / "workspace"
    project.mkdir()
    doc = definition(step("quiet", "local", "echo building\nexit 9", command_mode="checked"), roles=[WORK])
    run = await bind_and_run(manager, doc, {"project": str(project)})
    issue = run["steps"][0]["diagnostic"]
    assert issue["exit_code"] == 9 and issue["command"] == "exit 9" and issue["excerpt"] == "building"
    assert "退出码 9" in issue["reason"] and "具体报错" in issue["reason"]
    assert "retryable_step" in run
    project.rename(tmp_path / "old")
    project.mkdir()
    stale = manager.workflows.runner.get(run["id"])
    assert "retryable_step" not in stale and stale["retry_blocked_reason"]


@pytest.mark.parametrize("action", ["preflight", "status", "request-get"])
async def test_workflow_observation_never_registers_a_replaced_device(manager, tmp_path, action):  # noqa: F811
    manager.config.put("board", {"host": "127.0.0.1"})
    generation = manager.lifecycle.current("board")
    doc = definition(
        step("compile", "local", "exit 9", command_mode="checked"),
        step("deploy", "remote", "never", role="lab", needs=["compile"]),
        roles=[WORK, LAB],
    )
    run = await bind_and_run(manager, doc, {"project": str(tmp_path), "lab": "board"})
    assert run["state"] == "failed" and run["retryable_step"]["id"] == "compile"

    # An edit outside the manager hasn't been reviewed or registered yet.
    config = manager.config.read()
    config["targets"]["board"]["host"] = "127.0.0.2"
    atomic_json(manager.config.path, config)
    before = manager.store.db.total_changes
    if action == "preflight":
        with pytest.raises(RemoteError) as mismatch:
            await manager.dispatch("workflow.preflight", {"id": run["workflow_id"], "revision": run["revision"]})
        assert mismatch.value.code == "target_binding_changed"
    else:
        params = ({"run_id": run["id"]} if action == "status"
                  else {"id": run["workflow_id"], "request_id": run["request_id"]})
        observed = await manager.dispatch("workflow." + action, params)
        assert observed["state"] == "failed" and observed["retry_blocked_reason"]
        assert "retryable_step" not in observed
    assert manager.store.db.total_changes == before
    assert manager.lifecycle.current("board") != generation


@pytest.mark.skipif(os.name != "nt", reason="PowerShell command-block unwind semantics")
@pytest.mark.parametrize(("commands", "line", "code"), [
    (["echo building", "exit 37", "Set-Content ran unexpectedly"], 2, 37),
    (["echo building", "exit 0", "Set-Content ran unexpectedly"], 2, 1),
    (["echo building", "throw 'last command fault'"], 2, 1),
])
async def test_powershell_stops_once_and_preserves_nonzero(manager, tmp_path, commands, line, code):  # noqa: F811
    doc = definition(step("cmd", "local", "\n".join(commands), command_mode="checked"),
                     step("next", "local", "Set-Content ran unexpectedly", needs=["cmd"]), roles=[WORK])
    run = await bind_and_run(manager, doc, {"project": str(tmp_path)})
    issue = run["steps"][0]["diagnostic"]
    assert run["state"] == "failed" and not (tmp_path / "ran").exists()
    assert issue["exit_code"] == code and issue["line_number"] == line and issue["command"] == commands[line-1]
    if "throw" in commands[-1]:
        assert issue["reason"] == "last command fault"
    else:
        assert issue["excerpt"] == "building" and "没有记录到具体报错" in issue["reason"]


async def test_unknown_transfer_late_exact_receipt_never_resumes(manager, tmp_path, monkeypatch):  # noqa: F811
    dev, lab = tmp_path / "dev", tmp_path / "lab"
    doc = definition(step("send", "transfer", role="lab", from_role="dev", source="/payload", destination_dir="/"),
                     step("next", "remote", "never", role="lab", needs=["send"]), roles=[DEV, LAB])
    doc["version"] = 2
    async with place(manager, "build", dev, lambda cmd: 0), place(manager, "test", lab, lambda cmd: 0) as commands:
        (dev / "payload").write_bytes(b"only once")
        start, lookup = manager.transfer_start, manager.operation_request_get
        dispatched = []

        async def lost_after_dispatch(*args, **kwargs):
            original = await start(*args, **kwargs)
            dispatched.append(original)
            if original["direction"] == "upload":
                raise ConnectionResetError()
            return original

        def unavailable(_request):
            raise RemoteError("not_found", "not visible yet")

        monkeypatch.setattr(manager, "transfer_start", lost_after_dispatch)
        monkeypatch.setattr(manager, "operation_request_get", unavailable)
        run = await bind_and_run(manager, doc, {"dev": "build", "lab": "test"})
        assert run["state"] == "unknown" and "retryable_step" not in run
        pending = run["steps"][0]["diagnostic"]["receipts"][0]
        assert pending == {"purpose": "upload", "request_id": dispatched[-1]["request_id"], "status": "unconfirmed"}
        async with asyncio.timeout(5):
            while lookup(pending["request_id"])["state"] == "running":
                await asyncio.sleep(0.02)
        assert (lab / "payload").read_bytes() == b"only once"
        for mismatch in ({"target_generation": "another"}, {"remote_path": "/another"}, {"direction": "download"},
                         {"start_parameters_hash": "wrong"}, {"created_by": {"kind": "agent", "id": "other"}}):
            monkeypatch.setattr(manager, "operation_request_get", lambda request: {**lookup(request), **mismatch})
            assert manager.workflows.runner.get(run["id"])["steps"][0]["diagnostic"]["receipts"] == [pending]
        monkeypatch.setattr(manager, "operation_request_get", lookup)
        recovered = manager.workflows.runner.request_get(run["workflow_id"], "single-run")
        assert "retryable_step" not in recovered and recovered["state"] == "unknown"
        diagnostic = recovered["steps"][0]["diagnostic"]
        assert diagnostic["receipts"] == [{**pending, "id": dispatched[-1]["id"], "status": "confirmed",
                                            "observed_state": "succeeded"}]
        assert [link["id"] for link in diagnostic["logs"]] == [item["id"] for item in dispatched]
        assert [item["direction"] for item in dispatched] == ["download", "upload"] and not commands


def test_legacy_transfer_log_and_duplicate_pointers():
    spec = {"role": "receiver", "kind": "transfer", "workspace": "project", "source": "package", "destination": "/opt/pkg"}
    run = {"bindings": {"receiver": "board", "project": "/work"}}
    record = {"kind": "transfer", "state": "failed", "error": {"code": "content_conflict"},
              "resource": {"operation_id": "original"}}
    for pointers in ({}, {"upload_operation_id": "original"}):
        record["resource"].update(pointers)
        diagnostic = step_diagnostic(run, record, spec, 1)
        assert diagnostic["logs"] == [{"kind": "operation", "id": "original", "purpose": "upload"}]
        assert diagnostic["field"] == "destination" and "同名文件" in diagnostic["reason"]

"""Exercise workflow evidence through real public receipts and loopback SSH file channels."""
import hashlib
import json

import pytest

from remote_mng.errors import RemoteError
from remote_mng.extensions.packages import build
from remote_mng.extensions.registry import Registry
from test_workflow_places import DEV, LAB, place
from test_workflow_runner import definition, manager, step, wait_run  # noqa: F401


def install(mgr, tmp_path, permissions, result=None, fields=None):
    directory = tmp_path / "reporter"
    directory.mkdir()
    spec = {"id": "reporter", "version": "1.0.0", "name": "Reporter", "apiVersion": 1,
            "runtime": {"type": "declarative"}, "capabilities": [{
                "id": "read", "title": "Read", "contributions": ["workflow.steps"],
                "input": {"type": "object"}, "permissions": permissions, "result": result or {},
                "output": {"type": "object", "properties": {
                    key: {"type": kind} for key, kind in (fields or {}).items()}}}]}
    (directory / "extension.yaml").write_text(json.dumps(spec), encoding="utf-8")
    info = build(directory)
    Registry(mgr.config.home).install(info["path"], info["sha256"], permissions)


def workflow(*steps, roles=()):
    return {**definition(*steps, roles=roles), "version": 2}


def observe(**kwargs):
    return step("inspect", "extension", capability="reporter.read", **kwargs)


@pytest.mark.parametrize(("permission", "source"), [
    ("file.metadata.read", None), ("evidence.read", None), ("task.read", None),
    ("session.output.read", "report"), ("file.metadata.read", "report"), ("evidence.read", "report"),
])
async def test_reject_invalid_sources_before_any_dispatch(manager, tmp_path, permission, source):  # noqa: F811
    install(manager, tmp_path, [permission])
    doc = workflow(step("report", "report", "preview"), observe(needs=["report"],
                   **({"evidence_from": source} if source else {})))
    saved = await manager.dispatch("workflow.save", {"definition": doc})
    binding = {key: saved[key] for key in ("id", "revision")}
    with pytest.raises(RemoteError) as failed:
        await manager.dispatch("workflow.preflight", binding)
    assert failed.value.details["step_id"] == "inspect"
    assert failed.value.details["business_input"] == "not_sent"
    assert not (await manager.dispatch("extension.history"))["runs"]


@pytest.mark.parametrize(("role", "stage", "target"), [
    ("", "upload", "target"), ("dev", "download", "compile"), ("lab", "upload", "target"),
])
async def test_transfer_pins_the_matching_leg(manager, tmp_path, role, stage, target):  # noqa: F811
    fields = {"id": "string", "protocol": "string", "direction": "string", "sha256": "string",
              "bytes": "integer", "size": "integer"}
    install(manager, tmp_path, ["file.metadata.read", "evidence.read"],
            {key: "$read[file.metadata.read]." + key for key in fields} |
            {"digest": "$read[evidence.read].sha256"}, {**fields, "digest": "string"})
    action, = (await manager.dispatch("extension.list"))["actions"]
    assert action["workflow"] == {"available": True, "sources": ["transfer"]}
    source, destination = tmp_path / "build", tmp_path / "receiver"
    async with place(manager, "compile", source, lambda _: 0), place(manager, "target", destination, lambda _: 0):
        data = b"current binary"
        digest = hashlib.sha256(data).hexdigest()
        (source / "stage").mkdir()
        (source / "stage/test.pkg").write_bytes(data)
        (destination / "drop").mkdir()
        doc = workflow(step("send", "transfer", role="lab", from_role="dev",
                            source="/stage/test.pkg", destination_dir="/drop"),
                       observe(needs=["send"], evidence_from="send", role=role), roles=[DEV, LAB])
        runner = manager.workflows.runner
        job = await runner.start("deploy", doc, {"dev": "compile", "lab": "target"}, {}, "test-flow", 1)
        result = await wait_run(runner, job["id"])
        send, inspect = result["steps"]
        assert result["state"] == "succeeded", [(s["state"], s.get("error")) for s in result["steps"]]
        receipt = await manager.dispatch("extension.get", {"request_id": inspect["evidence"]["extension_request_id"]})
        assert receipt["context"]["target"] == target
        assert receipt["output"] == {"id": send["resource"][stage + "_operation_id"], "direction": stage,
                                     "protocol": "sftp", "size": len(data), "bytes": len(data),
                                     "sha256": digest, "digest": digest}


async def test_exit_code_is_taken_from_verified_result(manager, tmp_path):  # noqa: F811
    install(manager, tmp_path, ["evidence.read"], {"code": "$read[evidence.read].exit_code"}, {"code": "integer"})
    async with place(manager, "compile", tmp_path / "dev", lambda _: 0):
        doc = workflow(step("build", "remote", "build", role="dev"),
                       step("summary", "report", "overview", needs=["build"]),
                       observe(needs=["summary"], evidence_from="build"), roles=[DEV])
        runner = manager.workflows.runner
        job = await runner.start("build", doc, {"dev": "compile"}, {}, "test-flow", 1)
        result = await wait_run(runner, job["id"])
        assert result["state"] == "succeeded"
        assert json.loads(result["steps"][-1]["output"]) == {"code": 0}


async def test_large_output_cannot_be_silently_passed_as_the_receipt_id(manager, tmp_path):  # noqa: F811
    text = "x" * 5000
    install(manager, tmp_path, [], {"message": text}, {"message": "string"})
    doc = workflow(observe(), step("finish", "report", "{{steps.inspect.output}}", needs=["inspect"]))
    runner = manager.workflows.runner
    job = await runner.start("observe", doc, {}, {}, "test-flow", 1)
    result = await wait_run(runner, job["id"])
    first, second = result["steps"]
    assert first["state"] == "succeeded" and first["evidence"]["output_truncated"]
    assert not first["output"]
    assert second["state"] == "failed"
    receipt = await manager.dispatch("extension.get", {"request_id": first["evidence"]["extension_request_id"]})
    assert receipt["output"]["message"] == text

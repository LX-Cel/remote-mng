"""Agent-facing interactive test contracts: no replay, honest verdicts and bounded exports."""

import hashlib
import json
from types import SimpleNamespace
import zipfile

import pytest

from remote_mng import cli, mcp_server
from test_cli_mcp import fake_client  # noqa: F401


@pytest.mark.parametrize("argv,method,params", [
    (["catalog"], "test.catalog", {}),
    (["preflight", "--target", "board"], "test.preflight", {"target": "board", "parameters": {}}),
    (["request-get", "--target", "bmc", "--request-id", "r-1"],
     "test.request.get", {"target": "bmc", "request_id": "r-1"}),
    (["catalog", "--target", "bmc"], "test.catalog", {"target": "bmc"}),
    (["preflight", "prbs", "--target", "bmc", "--params", '{"duration":12}'],
     "test.preflight", {"test": "prbs", "target": "bmc", "parameters": {"duration": 12}}),
    (["run", "prbs", "--target", "bmc", "--request-id", "r-1", "--params", '{"duration":12}'],
     "test.run", {"test": "prbs", "target": "bmc", "parameters": {"duration": 12}, "request_id": "r-1"}),
    (["run", "prbs", "--target", "bmc", "--request-id", "r-1", "--expected-revision", "rev1"],
     "test.run", {"test": "prbs", "target": "bmc", "parameters": {}, "request_id": "r-1", "expected_revision": "rev1"}),
    (["list", "--target", "bmc", "--limit", "8"], "test.list", {"target": "bmc", "limit": 8}),
    (["status", "ti-1"], "test.get", {"id": "ti-1"}),
    (["get", "ti-1"], "test.get", {"id": "ti-1"}),
    (["logs", "ti-1", "--offset", "13", "--limit", "16"],
     "test.logs", {"id": "ti-1", "stream": "normalized", "offset": 13, "limit": 16}),
    (["logs", "ti-1", "--stream", "events"],
     "test.logs", {"id": "ti-1", "stream": "events", "offset": 0, "limit": 65536}),
    (["cancel", "ti-1", "--request-id", "cancel-1"], "test.cancel", {"id": "ti-1", "request_id": "cancel-1"}),
    (["cancel", "ti-1", "--request-id", "c", "--expected-state", "queued"],
     "test.cancel", {"id": "ti-1", "request_id": "c", "expected_state": "queued"}),
    (["reconcile", "ti-1", "--expected-state", "needs_attention"],
     "test.reconcile", {"id": "ti-1", "expected_state": "needs_attention"}),
    (["resolve", "ti-1", "--note", "checked", "--confirm", "--expected-state", "needs_attention"],
     "test.resolve", {"id": "ti-1", "note": "checked", "confirm": True, "expected_state": "needs_attention"}),
    (["cleanup", "ti-1", "--expected-state", "completed"],
     "test.cleanup", {"id": "ti-1", "dry_run": True, "expected_plan": None, "expected_state": "completed"}),
    (["reconcile", "ti-1"], "test.reconcile", {"id": "ti-1"}),
    (["resolve", "ti-1", "--note", "Operator verified device idle", "--confirm"],
     "test.resolve", {"id": "ti-1", "note": "Operator verified device idle", "confirm": True}),
    (["resume", "bmc"], "test.resume", {"target": "bmc"}),
    (["pause", "bmc"], "test.pause", {"target": "bmc"}),
    (["report", "ti-1", "--format", "junit"], "test.report", {"id": "ti-1", "format": "junit"}),
    (["config", "get"], "test.config.get", {}),
    (["cleanup", "ti-1"], "test.cleanup", {"id": "ti-1", "dry_run": True, "expected_plan": None}),
    (["cleanup", "ti-1", "--apply", "--expected-plan", "hash"],
     "test.cleanup", {"id": "ti-1", "dry_run": False, "expected_plan": "hash"}),
])
def test_cli_routes_same_domain_without_translating_verdict(fake_client, capsys, argv, method, params):  # noqa: F811
    fake_client.responses = [{"id": "ti-1", "state": "needs_attention", "verdict": "unknown", "reason": "link_lost"}]
    assert cli.main(["--json", "test", *argv]) == 2
    assert fake_client.calls == [(method, params)]
    assert json.loads(capsys.readouterr().out)["reason"] == "link_lost"


@pytest.mark.parametrize("apply", [False, True])
def test_config_requires_revision_and_previews_by_default(fake_client, tmp_path, capsys, apply):  # noqa: F811
    path = tmp_path / "测试规则.json"
    config = {"devices": {}, "definitions": {}, "settings": {}}
    path.write_text(json.dumps(config), encoding="utf-8")
    argv = ["--json", "test", "config", "put", "--file", str(path), "--revision", "r1"]
    assert cli.main(argv + (["--apply"] if apply else [])) == 0
    assert fake_client.calls == [("test.config.put", {
        "config": config, "expected_revision": "r1", "dry_run": not apply})]
    capsys.readouterr()


def test_parameter_file_preserves_types_and_unicode(fake_client, tmp_path, capsys):  # noqa: F811
    path = tmp_path / "params.json"
    parameters = {"lane": 4, "enabled": True, "label": "测试", "ratio": 1.5}
    path.write_text(json.dumps(parameters, ensure_ascii=False), encoding="utf-8-sig")
    assert cli.main(["test", "run", "ti", "--target", "bmc", "--request-id", "r1",
                     "--params-file", str(path), "--json"]) == 0
    assert fake_client.calls[0][1]["parameters"] == parameters
    capsys.readouterr()


def test_local_wait_only_queries_original_id(fake_client, capsys):  # noqa: F811
    fake_client.responses = [
        {"id": "ti-1", "state": "queued", "verdict": "not_evaluated"},
        {"id": "ti-1", "state": "running", "verdict": "not_evaluated"},
        {"id": "ti-1", "state": "completed", "verdict": "pass", "evidence": [{"offset": 14}]},
    ]
    assert cli.main(["test", "run", "ti", "--target", "bmc", "--request-id", "r1", "--wait", "--json"]) == 0
    assert [method for method, _ in fake_client.calls] == ["test.run", "test.get", "test.get"]
    assert fake_client.calls[1:] == [("test.get", {"id": "ti-1"})] * 2
    assert json.loads(capsys.readouterr().out)["verdict"] == "pass"


def test_wait_unknown_stops_and_preserves_reservation(fake_client, capsys):  # noqa: F811
    fake_client.responses = [
        {"id": "ti-1", "state": "running", "verdict": "not_evaluated"},
        {"id": "ti-1", "state": "needs_attention", "verdict": "unknown", "resources": ["board"]},
    ]
    assert cli.main(["test", "status", "ti-1", "--wait", "--json"]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["resources"] == ["board"]
    assert [method for method, _ in fake_client.calls] == ["test.get", "test.get"]


def test_local_wait_timeout_does_not_cancel_or_resubmit(fake_client, monkeypatch, capsys):  # noqa: F811
    fake_client.responses = [{"id": "ti-1", "state": "queued", "verdict": "not_evaluated"}]
    ticks = iter([100, 102])
    monkeypatch.setattr(cli, "time", SimpleNamespace(monotonic=lambda: next(ticks, 102)))
    assert cli.main(["test", "run", "ti", "--target", "bmc", "--request-id", "r1",
                     "--wait", "--wait-timeout", "1", "--json"]) == 124
    assert [method for method, _ in fake_client.calls] == ["test.run"]
    assert json.loads(capsys.readouterr().out)["wait_timed_out"] is True


@pytest.mark.parametrize("state,verdict,code", [
    ("queued", "not_evaluated", 0), ("running", "not_evaluated", 0),
    ("completed", "pass", 0), ("completed", "fail", 1),
    ("needs_attention", "unknown", 2), ("completed", "unknown", 2),
    ("cancelled", "not_evaluated", 1), ("rejected", "not_evaluated", 1),
])
def test_exit_codes_do_not_confuse_execution_with_verdict(fake_client, capsys, state, verdict, code):  # noqa: F811
    fake_client.responses = [{"id": "ti-1", "state": state, "verdict": verdict}]
    assert cli.main(["--json", "test", "status", "ti-1"]) == code
    assert json.loads(capsys.readouterr().out)["verdict"] == verdict


@pytest.mark.parametrize("argv", [
    ["run", "ti", "--target", "bmc"],
    ["run", "ti", "--target", "bmc", "--request-id", "r1", "--params", "[]"],
    ["run", "ti", "--target", "bmc", "--request-id", "r1", "--wait-timeout", "nan"],
    ["run", "ti", "--target", "bmc", "--request-id", "r1", "--wait-timeout", "-1"],
    ["resolve", "ti-1", "--note", "checked"],
    ["cancel", "ti-1"],
    ["logs", "ti-1", "--stream", "raw"],
    ["cleanup", "ti-1", "--apply"],
    ["catalog", "--task", "other-task", "--step-id", "step"],
])
def test_invalid_or_unsafe_requests_do_not_reach_daemon(fake_client, capsys, argv):  # noqa: F811
    assert cli.main(["--json", "test", *argv]) == 2
    assert fake_client.calls == []
    assert "error" in json.loads(capsys.readouterr().out)


def test_replay_uses_local_evidence_without_mutating_configuration(fake_client, tmp_path, capsys):  # noqa: F811
    transcript = tmp_path / "capture.txt"
    definition = tmp_path / "definition.json"
    text = "\x1b[32mPASS\x1b[0m\r\n中文\r覆盖\b\n"
    transcript.write_bytes(text.encode("utf-8"))
    definition.write_text('{"success_pattern":"PASS"}', encoding="utf-8")
    assert cli.main(["test", "replay", "proposed", "--file", str(transcript),
                     "--definition-file", str(definition), "--json"]) == 0
    assert fake_client.calls == [("test.replay", {"test": "proposed", "text": text,
                                                  "definition": {"success_pattern": "PASS"}})]
    capsys.readouterr()


def test_junit_export_is_exact_and_cannot_overwrite(fake_client, tmp_path, capsys):  # noqa: F811
    report = {"id": "ti-1", "state": "completed", "verdict": "fail", "format": "junit",
              "content": '<testsuite><testcase name="中文"><failure/></testcase></testsuite>'}
    destination = tmp_path / "report.xml"
    argv = ["test", "report", "ti-1", "--format", "junit", "--output", str(destination), "--json"]
    fake_client.responses = [report]
    assert cli.main(argv) == 1
    assert destination.read_text(encoding="utf-8") == report["content"]
    output = json.loads(capsys.readouterr().out)
    assert output["export"]["bytes"] == len(report["content"].encode("utf-8"))
    fake_client.responses = [{**report, "content": "replacement"}]
    assert cli.main(argv) == 1
    assert destination.read_text(encoding="utf-8") == report["content"]
    assert "error" in json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("tool,arguments,method,expected", [
    ("test_config_get", {}, "test.config.get", {}),
    ("test_request_get", {"target": "bmc", "request_id": "r"}, "test.request.get", {"target": "bmc", "request_id": "r"}),
    ("test_config_put", {"config": {}, "expected_revision": "r"}, "test.config.put",
     {"config": {}, "expected_revision": "r", "dry_run": True}),
    ("test_catalog", {}, "test.catalog", {}),
    ("test_preflight", {"target": "board"}, "test.preflight", {"target": "board", "parameters": {}}),
    ("test_preflight", {"target": "bmc", "test": "ti"}, "test.preflight",
     {"target": "bmc", "test": "ti", "parameters": {}}),
    ("test_run", {"target": "bmc", "test": "ti", "request_id": "r"}, "test.run",
     {"target": "bmc", "test": "ti", "parameters": {}, "request_id": "r"}),
    ("test_run", {"target": "bmc", "test": "ti", "request_id": "r", "expected_revision": "rev1"}, "test.run",
     {"target": "bmc", "test": "ti", "parameters": {}, "request_id": "r", "expected_revision": "rev1"}),
    ("test_list", {"target": "bmc"}, "test.list", {"target": "bmc", "limit": 100}),
    ("test_get", {"id": "t"}, "test.get", {"id": "t"}),
    ("test_logs", {"id": "t"}, "test.logs", {"id": "t", "stream": "normalized", "offset": 0, "limit": 65536}),
    ("test_cancel", {"id": "t", "request_id": "c"}, "test.cancel", {"id": "t", "request_id": "c"}),
    ("test_cancel", {"id": "t", "request_id": "c", "expected_state": "queued"},
     "test.cancel", {"id": "t", "request_id": "c", "expected_state": "queued"}),
    ("test_reconcile", {"id": "t", "expected_state": "needs_attention"},
     "test.reconcile", {"id": "t", "expected_state": "needs_attention"}),
    ("test_resolve", {"id": "t", "note": "checked", "expected_state": "needs_attention"},
     "test.resolve", {"id": "t", "note": "checked", "confirm": False, "expected_state": "needs_attention"}),
    ("test_cleanup", {"id": "t", "expected_state": "completed"},
     "test.cleanup", {"id": "t", "dry_run": True, "expected_plan": None, "expected_state": "completed"}),
    ("test_reconcile", {"id": "t"}, "test.reconcile", {"id": "t"}),
    ("test_resolve", {"id": "t", "note": "manual"}, "test.resolve", {"id": "t", "note": "manual", "confirm": False}),
    ("test_resume", {"target": "bmc"}, "test.resume", {"target": "bmc"}),
    ("test_pause", {"target": "bmc"}, "test.pause", {"target": "bmc"}),
    ("test_replay", {"test": "ti", "text": "DONE"}, "test.replay", {"test": "ti", "text": "DONE"}),
    ("test_replay", {"test": "ti", "text": "DONE t1", "run_id": "t1"}, "test.replay",
     {"test": "ti", "text": "DONE t1", "run_id": "t1"}),
    ("test_report", {"id": "t", "format": "junit"}, "test.report", {"id": "t", "format": "junit"}),
    ("test_cleanup", {"id": "t"}, "test.cleanup", {"id": "t", "dry_run": True, "expected_plan": None}),
])
async def test_mcp_shares_cli_domain_contract(fake_client, tool, arguments, method, expected):  # noqa: F811
    fake_client.responses = [{"id": "t", "verdict": "unknown", "reason": "connection_lost"}]
    result = await mcp_server.create_server().call_tool(tool, arguments)
    assert not result.is_error
    assert result.structured_content["verdict"] == "unknown"
    assert fake_client.calls == [(method, expected)]


async def test_mcp_annotations_distinguish_query_commands_from_observation(fake_client):  # noqa: F811
    from mcp.server.mcpserver.exceptions import ToolError
    server = mcp_server.create_server()
    definitions = {item.name: item for item in await server.list_tools()}
    for name in ("test_catalog", "test_get", "test_request_get", "test_logs", "test_report", "test_preflight", "test_replay"):
        assert definitions[name].annotations.read_only_hint
    for name in ("test_run", "test_cancel", "test_reconcile", "test_resolve", "test_pause", "test_resume", "test_config_put", "test_cleanup"):
        assert definitions[name].annotations.destructive_hint
    assert "request_id" in definitions["test_run"].input_schema["required"]
    assert not definitions["test_export"].annotations.read_only_hint
    assert "include_raw" not in definitions["test_export"].input_schema["properties"]
    assert definitions["test_resolve"].input_schema["properties"]["confirm"]["default"] is False
    with pytest.raises(ToolError, match="invalid_stream"):
        await server.call_tool("test_logs", {"id": "t", "stream": "raw"})
    assert fake_client.calls == []


def test_schema_is_discoverable_without_starting_manager(fake_client):  # noqa: F811
    schema = cli.command_schema()
    commands = schema["cli"]["commands"]["test"]["commands"]
    assert {"run", "status", "logs", "cancel", "reconcile", "replay", "config", "simulator"} <= commands.keys()
    assert schema["result_contract"]["interactive_tests"]["submit"] == "Accepted/queued is not a passing test"
    assert not fake_client.instances and not fake_client.calls


def snapshot():
    return [{"report": {"run": {"id": "t", "state": "completed", "verdict": "fail",
                                "log_sizes": {"normalized": 7}, "token": "private"},
                        "events": [{"event": "completed", "secret": "private"}]}},
            {"offset": 0, "next_offset": 3, "size": 7, "data": "中", "data_base64": "private"},
            {"offset": 3, "next_offset": 12, "size": 12, "data": "文\nlater"}]


def test_raw_export_rejects_json_before_rpc(fake_client, capsys, tmp_path):  # noqa: F811
    path = tmp_path / "forbidden.zip"
    assert cli.main(["--json", "test", "export", "a" * 32, "--output", str(path), "--include-raw"]) == 1
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "raw_confirmation_required"
    assert fake_client.calls == [] and not path.exists()


def assert_snapshot(path, receipt):
    assert receipt["verdict"] == "fail"
    assert receipt["export"]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert receipt["export"]["includes_raw"] is False
    with zipfile.ZipFile(path) as archive:
        assert "raw.bin" not in archive.namelist()
        assert all(b"private" not in archive.read(item) for item in archive.namelist())
        assert archive.read("normalized.log") == "中文\n".encode()


def test_cli_evidence_export_is_a_snapshot_and_never_overwrites(fake_client, tmp_path, capsys):  # noqa: F811
    path = tmp_path / "证据.zip"
    argv = ["--json", "test", "export", "t", "--output", str(path)]
    fake_client.responses = snapshot()
    assert cli.main(argv) == 1
    receipt = json.loads(capsys.readouterr().out)
    assert_snapshot(path, receipt)
    assert cli.main(argv) == 1
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "destination_exists"
    assert_snapshot(path, receipt)


async def test_mcp_evidence_export_only_requests_normalized_logs(fake_client, tmp_path):  # noqa: F811
    path = tmp_path / "evidence.zip"
    fake_client.responses = snapshot()
    result = await mcp_server.create_server().call_tool("test_export", {"id": "t", "output": str(path)})
    assert_snapshot(path, result.structured_content)
    assert [params["stream"] for method, params in fake_client.calls if method == "test.logs"] == [
        "normalized", "normalized"]


def test_unsafe_archive_fails_without_a_partial_file(fake_client, tmp_path, capsys):  # noqa: F811
    fake_client.responses = snapshot()
    fake_client.responses[2]["gap"] = True
    assert cli.main(["--json", "test", "export", "t", "--output", str(tmp_path / "result.zip")]) == 1
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "test_archive_gap"
    assert not list(tmp_path.iterdir())


def test_queued_snapshot_excludes_output_created_after_the_report(fake_client, tmp_path, capsys):  # noqa: F811
    fake_client.responses = [{"report": {"run": {"id": "t", "state": "queued"}, "archive": []}},
                             {"data": "later", "size": 5, "next_offset": 5}]
    path = tmp_path / "queued.zip"
    assert cli.main(["--json", "test", "export", "t", "--output", str(path)]) == 0
    assert json.loads(capsys.readouterr().out)["export"]["streams"]["normalized"]["snapshot_end"] == 0
    with zipfile.ZipFile(path) as archive:
        assert not archive.read("normalized.log")

"""CLI-first storage recovery and MCP share the same reviewed domain actions."""
import json

import pytest

from remote_mng import cli, mcp_server
from remote_mng.errors import RemoteError
from test_cli_mcp import fake_client  # noqa: F401


@pytest.mark.parametrize("paths", [[], ["/tmp/one", "/data/helper with spaces"]])
def test_cli_storage_preserves_explicit_paths_and_report(fake_client, capsys, paths):  # noqa: F811
    argv = ["helper", "storage", "board", "--json"]
    for path in paths:
        argv.extend(["--path", path])
    fake_client.responses = [{"plan_id": "reviewed", "execution": {"protocol": "telnet", "uid": 0}}]
    assert cli.main(argv) == 0
    assert fake_client.calls == [("job.storage", {"target": "board", **({"paths": paths} if paths else {})})]
    assert json.loads(capsys.readouterr().out)["plan_id"] == "reviewed"


def test_cli_install_at_requires_confirmation_before_any_rpc(fake_client, capsys):  # noqa: F811
    argv = ["helper", "install-at", "board", "/tmp/helper", "--plan-id", "p", "--revision", "r", "--generation", "g"]
    assert cli.main(argv) != 0
    assert fake_client.calls == []
    capsys.readouterr()
    assert cli.main([*argv, "--confirm", "--json"]) == 0
    assert fake_client.calls == [("job.storage.install", {"target": "board", "path": "/tmp/helper",
        "plan_id": "p", "expected_revision": "r", "expected_target_generation": "g", "confirmed": True})]


@pytest.mark.parametrize("paths", [None, ["/tmp/helper with spaces"]])
async def test_mcp_storage_preserves_probe_contract(fake_client, paths):  # noqa: F811
    args = {"target": "board", **({"paths": paths} if paths is not None else {})}
    fake_client.responses = [{"plan_id": "p", "execution": {"uid": 0}, "candidates": []}]
    result = await mcp_server.create_server().call_tool("helper_storage", args)
    assert fake_client.calls == [("job.storage", args)]
    assert result.structured_content["plan_id"] == "p"


async def test_mcp_install_at_defaults_to_unconfirmed_and_preserves_binding(fake_client):  # noqa: F811
    args = {"target": "board", "path": "/tmp/helper", "plan_id": "p",
            "expected_revision": "r", "expected_target_generation": "g"}
    await mcp_server.create_server().call_tool("helper_install_at", args)
    assert fake_client.calls == [("job.storage.install", {**args, "confirmed": False})]


async def test_mcp_saved_config_failure_preserves_recovery_evidence_without_retry(fake_client):  # noqa: F811
    from mcp.server.mcpserver.exceptions import ToolError

    args = {"target": "board", "path": "/tmp/helper", "plan_id": "p",
            "expected_revision": "r", "expected_target_generation": "g", "confirmed": True}
    fake_client.responses = [RemoteError("helper_directory_unwritable", "Write failed",
        {"configuration_saved": True, "helper_dir": "/tmp/helper", "execution": {"protocol": "telnet", "uid": 0}})]
    with pytest.raises(ToolError) as error:
        await mcp_server.create_server().call_tool("helper_install_at", args)
    text = str(error.value)
    payload = json.loads(text[text.index("{"):])
    assert payload["code"] == "helper_directory_unwritable"
    assert payload["details"]["configuration_saved"] is True
    assert payload["details"]["execution"]["protocol"] == "telnet"
    assert fake_client.calls == [("job.storage.install", args)]


async def test_storage_mcp_tools_do_not_claim_readonly_for_write_probe(fake_client):  # noqa: F811
    listed = {tool.name: tool for tool in await mcp_server.create_server().list_tools()}
    for name in ("helper_storage", "helper_install_at"):
        assert listed[name].annotations.destructive_hint
        assert not listed[name].annotations.read_only_hint
    assert listed["helper_install_at"].input_schema["properties"]["confirmed"]["default"] is False
    assert fake_client.calls == []

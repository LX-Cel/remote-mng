"""Public CLI demo against isolated devices, without a browser or user installation."""
import asyncio
import json
import os
import sys

import pytest

from remote_mng.client import Client
from remote_mng.demo import run
from remote_mng.errors import RemoteError


async def test_demo_keeps_existing_directories_untouched(tmp_path):
    with pytest.raises(RemoteError, match="覆盖"):
        await run(tmp_path, once=True)
    assert not list(tmp_path.iterdir())


async def test_demo_cli_includes_baseline_stale_block_and_fixed_flow(tmp_path):
    directory = tmp_path / "lab"
    user = tmp_path / "unrelated"
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-B", "-m", "remote_mng", "--json", "demo", "--directory", str(directory),
        env=dict(os.environ, RMG_HOME=str(user), CLAUDE_CONFIG_DIR=str(tmp_path / "claude"),
                 RMG_INSTALL_ROOT=str(tmp_path / "unused")),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        summary = json.loads(await asyncio.wait_for(proc.stdout.readline(), 60))
        assert "url" not in summary and summary["simulator"] and not user.exists()
        home = directory / "home"
        assert str(home) == summary["home"]
        client = Client(home, autostart=False)
        assert summary["baseline_verdict"] == "pass" and summary["test_state"] == "skipped"
        failed = await client.call("workbench.report", {"run_id": summary["run_id"]})
        assert failed["baseline"] == summary["baseline"]
        assert failed["timeline"][2]["verification"] == "sha256"
        assert failed["timeline"][0]["download_operation_id"] and failed["timeline"][2]["upload_operation_id"]
        assert failed["timeline"][0]["sha256"] == failed["timeline"][2]["sha256"]
        assert failed["timeline"][4]["version_matched"] is False
        assert failed["test_verdict"] != "pass"
        assert any(c["field"] == "version_id" and c["before"] == "demo-v2" and c["after"] == "demo-v1"
                   for c in failed["changes"])
        with pytest.raises(RemoteError, match="已有工作流"):
            await client.call("workbench.draft", {"ids": [failed["timeline"][4]["operation_id"]]})
        with pytest.raises(RemoteError, match="已有工作流"):
            await client.call("workbench.draft", {"ids": [failed["timeline"][2]["upload_operation_id"]]})
        from remote_mng import agent_actions
        ref = {"id": summary["workflow_id"], "revision": summary["revision"]}
        review = await client.call("workflow.preflight", ref)
        args = {**ref, "request_id": "review-fixed", "review_token": review["review_token"]}
        fixed = await agent_actions.workflow_run(client.call, args, 30)
        assert fixed["state"] == "succeeded" and fixed["test_verdict"] == "pass"
        assert fixed["baseline"] == summary["baseline"]
        assert (await agent_actions.workflow_run(client.call, args, 30))["id"] == fixed["id"]
        assert len((await client.call("workflow.runs", {"id": ref["id"]}))["runs"]) == 3
        await client.call("server.stop")
        assert await asyncio.wait_for(proc.wait(), 20) == 0
        assert not client.info_path.exists() and not user.exists()
        assert not list((directory / "devices").glob("*.key"))
    finally:
        if proc.returncode is None:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), 10)

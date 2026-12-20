"""Creating a reusable task only inspects the original, independently verified records."""
import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from remote_mng import workbench
from remote_mng.dashboard import install_dashboard
from remote_mng.errors import RemoteError
from test_console_api import TOKEN, headers
from test_shared_terminal_cli import workbench as terminal  # noqa: F401
from test_workflow_places import DEV, place
from test_workflow_runner import definition, manager, step, wait_run  # noqa: F401


async def test_history_page_explains_rejections_without_revealing_commands(terminal):  # noqa: F811
    mgr, cli, connections = terminal
    command = await cli("run", "board", "make", "--request-id", "compile")
    rid = command["id"]
    original = mgr.store.get(rid)
    rejected = {
        "private": {"sensitive": True},
        "clipped": {"command_truncated": True},
        "gap": {"observation": {"exit_code": 0, "gap": True}},
        "incomplete": {"observation": None},
        "unverified": {"kind": "transfer", "result": {"verification": "sha256"},
                       "remote_path": "/upload", "local_path": "upload", "direction": "upload"},
        "failed": {"exit_code": 1},
        "unknown": {"state": "unknown"},
        "typed": {"kind": "session_step"},
        "changed": {"target_generation": "previous"},
    }
    for key, fields in rejected.items():
        mgr.store.put({**original, "id": key, "command": "do-not-echo", **fields})
    ids = [rid, *rejected]
    app = web.Application()
    install_dashboard(app, mgr, TOKEN, lambda: {})
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        path = "/ui/api/workbench/draft"
        body = {"ids": ids, "review_only": True}
        assert (await client.post(path, json=body)).status in (401, 403)
        response = await client.post(path, json=body, headers=headers(client))
        result = (await response.json())["result"]
    assert "do-not-echo" not in json.dumps(result)
    first, *blocked = result["items"]
    assert first == {"id": rid, "preview": "make", "reusable": True}
    assert len(blocked) == len(rejected) and all(not it["reusable"] and it["reason"] for it in blocked)
    draft = workbench.draft(mgr, [rid])
    assert draft["review"][0]["confirm_shell"]
    assert "cwd" not in draft["definition"]["steps"][0]
    mgr.store.update(rid, state="unknown")
    with pytest.raises(RemoteError):
        workbench.draft(mgr, [rid])
    with pytest.raises(RemoteError):
        workbench.draft(mgr, [rid], review_only="true")
    assert len(connections[0].writes) == 2  # Original probe and make.


async def test_capture_offers_valid_same_target_links_without_guessing(manager, tmp_path):  # noqa: F811
    async with place(manager, "build", tmp_path / "dev", lambda _: 0), place(manager, "lab", tmp_path / "lab", lambda _: 0):
        def record(id, target, **values):
            manager.store.put({"id": id, "kind": "exec", "state": "succeeded", "target": target, "command": id,
                               "requires_environment": False, "result": {"exit_code": 0}, "created_at": len(ids),
                               **values})
            ids.append(id)

        ids = []
        record("make", "build", cwd="/project")
        record("check", "lab")
        record("ship", "lab", kind="transfer", direction="relay", source_target="build",
               source_target_generation=manager.target_check_binding("build")["target_generation"],
               source_remote_path="/project/out/pkg", remote_path="/drop/pkg",
               result={"verification": "sha256", "sha256": "a" * 64})
        record("load", "lab")
        record("finish", "build")
        proposal = workbench.draft(manager, ids[::-1])
        assert [item["id"] for item in proposal["review"]] == ids
        _, _, ship, load, finish = proposal["review"]
        assert ship["possible_producers"] == ["step1"] and not ship["confirm_local_file"]
        assert load["received_directories"] == ["step3"] and not finish["received_directories"]
        doc = proposal["definition"]
        assert not doc.get("path_links")
        assert "produces" not in doc["steps"][0] and "cwd" not in doc["steps"][3]
        assert doc["steps"][2]["source"] == "/project/out/pkg"


async def test_history_preserves_workflow_checks_and_returns_original_run(manager, tmp_path):  # noqa: F811
    async with place(manager, "build", tmp_path / "dev", lambda _: 0) as calls:
        doc = definition(step("build", "remote", "make", role="dev"), roles=[DEV])
        runner = manager.workflows.runner
        run = await runner.start("build", doc, {"dev": "build"}, {}, "once", 1)
        done = await wait_run(runner, run["id"])
        rid = done["steps"][0]["resource"]["operation_id"]
        (item,) = workbench.draft(manager, [rid], review_only=True)["items"]
        assert not item["reusable"] and item["workflow_run_id"] == run["id"]
        assert "preview" not in item
        with pytest.raises(RemoteError, match="已有工作流"):
            workbench.draft(manager, [rid])
        assert calls == ["make"]

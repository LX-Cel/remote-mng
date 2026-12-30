"""A console submit and an Agent handoff must identify exactly the same execution."""
import asyncio
import json
import os
import sys
from urllib.parse import parse_qs, urlsplit

import aiohttp
import pytest

from remote_mng import cli, mcp_server
from remote_mng.client import Client
from remote_mng.core import Manager
from remote_mng.errors import RemoteError


async def test_shared_run_across_console_cli_and_mcp(tmp_path):
    home = tmp_path / "shared manager"
    client = Client(home, autostart=False)
    manager = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "remote_mng", "--home", str(home), "server", "run",
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    parser = cli.build_parser()

    async def command(*args):
        return await cli.dispatch(parser.parse_args(["--json", "--home", str(home), "workflow", *args]))

    try:
        async with asyncio.timeout(30):
            while not await client.healthy(client.info()):
                assert manager.returncode is None
                await asyncio.sleep(0.05)
        doc = {"format": "remote-mng.workflow", "version": 1, "name": "Händoff", "description": "",
               "roles": [{"key": "value", "label": "项目", "kind": "workspace"}], "requires": [], "steps": [
                   {"id": "review", "kind": "confirm", "label": "核对结果", "role": "", "action": "",
                    "needs": [], "when": "success"},
                   {"id": "receipt", "kind": "report", "label": "记录", "role": "", "action": "shared-receipt",
                    "needs": ["review"], "when": "success"}]}
        doc["steps"].append({"id": "ready", "kind": "local", "role": "value", "label": "Verify readiness",
                             "needs": ["receipt"], "when": "success", "command_mode": "checked",
                             "action": "Get-Item -LiteralPath ready" if os.name == "nt" else "test -f ready"})
        file = tmp_path / "source.json"
        file.write_text(json.dumps(doc), encoding="utf-8")
        flow = await command("save", "--file", str(file), "--request-id", "create")
        url = urlsplit((await client.call("server.ui"))["url"])
        origin = f"{url.scheme}://{url.netloc}"
        token = parse_qs(url.fragment)["token"][0]
        headers = {"Origin": origin, "Authorization": "Bearer " + token}
        async with aiohttp.ClientSession(headers=headers) as http:
            async def console(action, fields, error=None):
                async with http.post(f"{origin}/ui/api/workflows/{action}", json=fields) as resp:
                    result = await resp.json()
                    if error is not None:
                        assert not result["ok"] and result["error"]["code"] == error
                        return result["error"]["details"]
                    assert result["ok"], result.get("error")
                    return result["result"]

            async def pending_workflow_decisions():
                async with http.get(f"{origin}/ui/api/overview") as resp:
                    snapshot = await resp.json()
                assert snapshot["ok"]
                result = snapshot["result"]
                decisions = {item["workflow_run_id"]: item["decision"]["kind"]
                             for item in result["attention"] if "workflow_run_id" in item}
                assert result["counts"]["attention"] == len(decisions)
                return decisions

            assert (await console("get", {"id": flow["id"]}))["definition"] == doc
            flow = await console("bind", {"id": flow["id"], "revision": flow["revision"],
                                          "bindings": {"value": str(tmp_path)}})
            assert flow["bindings"] == (await command("get", flow["id"]))["bindings"] == {"value": str(tmp_path)}
            run = await console("run", {"id": flow["id"], "revision": flow["revision"], "request_id": "one-start"})
            rid = run["id"]
            assert (await command("request-get", flow["id"], "--request-id", "one-start"))["id"] == rid
            assert (await command("status", rid, "--wait"))["state"] == "waiting"
            assert await pending_workflow_decisions() == {rid: "confirm"}
            deletion = {"id": flow["id"], "revision": flow["revision"], "request_id": "delete-handoff"}
            in_use = await console("delete", deletion, error="workflow_in_use")
            assert in_use["run_id"] == rid and in_use["state"] == "waiting"
            # Reloading the library or reconnecting an Agent cannot create a duplicate run.
            assert (await command("run", flow["id"], "--revision", str(flow["revision"]), "--request-id", "one-start"))["id"] == rid
            server = mcp_server.create_server(home)
            approved = await server.call_tool("workflow_approve", {"run_id": rid, "step_id": "review"})
            assert approved.structured_content["id"] == rid
            failed = await command("status", rid, "--wait")
            retry = (await console("status", {"run_id": rid}))["retryable_step"]
            assert retry["id"] == "ready" and failed["retryable_step"] == retry
            assert await pending_workflow_decisions() == {}
            (tmp_path / "ready").touch()
            assert (await command("retry", rid, "ready", "--expected-request-id", retry["request_id"]))["id"] == rid
            recovered = await server.call_tool("workflow_retry", {"run_id": rid, "step_id": "ready",
                                                                 "expected_request_id": retry["request_id"]})
            assert recovered.structured_content["id"] == rid
            finished = await command("status", rid, "--wait")
            from_mcp = await server.call_tool("workflow_status", {"run_id": rid})
            assert finished == from_mcp.structured_content == await console("status", {"run_id": rid})
            assert finished["state"] == "succeeded" and finished["steps"][1]["output"] == "shared-receipt"
            assert len(finished["steps"][2]["attempts"]) == 1
            op = finished["steps"][2]["resource"]["operation_id"]
            review = await command("draft", op, "missing-id", "--review-only")
            assert review == (await server.call_tool("workflow_draft", {
                "ids": [op, "missing-id"], "review_only": True,
            })).structured_content
            assert all(not item["reusable"] and "preview" not in item for item in review["items"])
            assert review["items"][0]["workflow_run_id"] == rid
            with pytest.raises(RemoteError) as rejected:
                await command("draft", op)
            assert rejected.value.code == "draft_not_reusable"
            assert (await console("runs", {"id": flow["id"]}))["total"] == 1
            directory = await console("list", {"summary": True, "query": "HÄND"})
            assert directory["total"] == 1
            assert directory["workflows"][0]["devices"] == []
            assert directory["workflows"][0]["latest_run"] == {"id": rid, "state": "succeeded"}
            assert "latest_run" not in (await command("list"))["workflows"][0]
            async with http.get(f"{origin}/ui/api/overview") as resp:
                snapshot = await resp.json()
            assert {item["action"] for item in snapshot["result"]["audit"]} == {
                "workflow.bind", "workflow.run", "workflow.delete",
            }
            removed = {"id": flow["id"], "revision": flow["revision"], "deleted": True}
            assert await console("delete", deletion) == await console("delete", deletion) == removed
            assert (await console("list", {"query": "HÄND"}))["total"] == 0
            history = await console("status", {"run_id": rid})
            assert history["workflow_deleted"] and history["steps"][1]["output"] == "shared-receipt"
            assert (await server.call_tool("workflow_status", {"run_id": rid})).structured_content == history

            # A second workflow is authored via CLI, started via MCP and resumed
            # in the console. Repeating a lost selection from the CLI must be read-only.
            script = tmp_path / "build.py"
            script.write_text("from pathlib import Path\nfor name in ('one.pkg', 'two.pkg'):\n"
                              "    Path(name).write_bytes(b'pkg')\n", encoding="utf-8")
            doc.update(version=2, name="Choose a build", requires=["build.py"], steps=[
                {"id": "build", "kind": "local", "role": "value", "label": "Build", "script": "build.py",
                 "produces": "*.pkg", "needs": [], "when": "success"}])
            file.write_text(json.dumps(doc), encoding="utf-8")
            choice_flow = await command("save", "--file", str(file), "--request-id", "create-build")
            ref = {"id": choice_flow["id"], "revision": choice_flow["revision"]}
            ref["revision"] = (await console("bind", {**ref, "bindings": {"value": str(tmp_path)}}))["revision"]
            preview = await command("preflight", ref["id"], "--revision", str(ref["revision"]))
            assert (await server.call_tool("workflow_preflight", ref)).structured_content == preview
            started = await server.call_tool("workflow_run", {**ref, "request_id": "build-once"})
            run_id = started.structured_content["id"]
            waiting = await command("status", run_id, "--wait")
            assert await pending_workflow_decisions() == {run_id: "select_file"}
            attempt = waiting["steps"][0]["resource"]["request_id"]
            path = str(tmp_path / "two.pkg")
            await console("select-file", {"run_id": run_id, "step_id": "build", "path": path,
                                          "expected_request_id": attempt})
            assert (await command("select-file", run_id, "build", "--path", path,
                                  "--expected-request-id", attempt))["id"] == run_id
            selected = await command("status", run_id, "--wait")
            assert selected["state"] == "succeeded" and selected["steps"][0]["output"] == path
            assert (await server.call_tool("workflow_status", {"run_id": run_id})).structured_content == selected

            # An Agent finds the very same collision displayed in the browser, then
            # another caller looks up the recorded decision with the original IDs.
            receiver = tmp_path / "receiver"
            receiver.mkdir()
            (receiver / "two.pkg").write_bytes(b"previous")
            doc.update(name="Confirm one replacement", requires=[])
            doc["roles"].append({"key": "dest", "label": "接收项目", "kind": "workspace"})
            doc["steps"] = [{"id": "ship", "kind": "transfer", "label": "传文件", "role": "dest",
                             "from_role": "value", "source": "two.pkg", "destination_dir": ".", "needs": [], "when": "success"}]
            file.write_text(json.dumps(doc), encoding="utf-8")
            saved = await command("save", "--file", str(file), "--request-id", "save-ship")
            bound = await console("bind", {"id": saved["id"], "revision": saved["revision"],
                                           "bindings": {"value": str(tmp_path), "dest": str(receiver)}})
            started = await console("run", {"id": saved["id"], "revision": bound["revision"], "request_id": "ship-once"})
            rid = started["id"]
            waiting = (await command("status", rid, "--wait"))["steps"][0]
            conflict = waiting["conflict"]
            assert await pending_workflow_decisions() == {rid: "conflict"}
            assert (receiver / "two.pkg").read_bytes() == b"previous"
            assert (await console("status", {"run_id": rid}))["steps"][0]["conflict"] == conflict
            intent = {"run_id": rid, "step_id": "ship", "expected_request_id": waiting["resource"]["request_id"],
                      "conflict_id": conflict["id"], "decision": "overwrite"}
            assert (await server.call_tool("workflow_resolve_conflict", intent)).structured_content["id"] == rid
            assert (await command("status", rid, "--wait"))["state"] == "succeeded"
            assert await pending_workflow_decisions() == {}
            assert (await command("resolve-conflict", rid, "ship", "--expected-request-id", intent["expected_request_id"],
                                  "--conflict-id", conflict["id"], "--decision", "overwrite"))["id"] == rid
            assert (receiver / "two.pkg").read_bytes() == (tmp_path / "two.pkg").read_bytes()

            temporary_receiver = tmp_path / "temporary receiver"
            drop = temporary_receiver / "drop"
            drop.mkdir(parents=True)
            options = {"bindings": {"dest": str(temporary_receiver)}, "paths": {"ship": {"destination_dir": "drop"}}}
            ref = {"id": bound["id"], "revision": bound["revision"]}
            flags = ("--revision", str(bound["revision"]), "--binding", f"dest={temporary_receiver}",
                     "--path", "ship.destination_dir=drop")
            params = {**ref, "run_settings": options}
            config = await command("run-config", bound["id"], *flags)
            assert config == await console("run-config", params)
            assert config["bindings"]["dest"] == str(temporary_receiver)
            assert not config["missing_paths"]
            preview = await command("preflight", bound["id"], *flags)
            assert preview == (await server.call_tool("workflow_preflight", params)).structured_content
            temporary = await console("run", {**params, "request_id": "ship-temporary",
                                              "review_token": preview["review_token"]})
            recovered = await command("run", bound["id"], *flags, "--request-id", "ship-temporary",
                                      "--review-token", preview["review_token"])
            assert recovered["id"] == temporary["id"]
            finished = await command("status", temporary["id"], "--wait")
            assert finished["state"] == "succeeded"
            assert finished["bindings"]["dest"] == str(temporary_receiver)
            assert finished["definition"]["steps"][0]["destination_dir"] == "drop"
            assert (drop / "two.pkg").read_bytes() == (receiver / "two.pkg").read_bytes()
            assert (await command("get", bound["id"])) == bound

            # Selecting an environment is explicit on automation surfaces. All three
            # interfaces use the same local list and the same effective review token.
            local = await command("environment", "list", bound["id"])
            assert local == await console("environments", {"id": bound["id"]})
            assert local["environment_revision"] == 0 and not local["environments"]
            settings = tmp_path / "settings.json"
            settings.write_text(json.dumps(options), encoding="utf-8-sig")
            base = (bound["id"], "--revision", str(bound["revision"]))
            created = await command("environment", "save", bound["id"], "交付", *base[1:],
                                    "--environment-revision", "0", "--request-id", "env-save",
                                    "--settings", str(settings), "--make-default")
            eid = created["environment_id"]
            selected = {**ref, "environment_id": eid}
            assert created["default_environment_id"] == eid
            assert (await server.call_tool("workflow_environments", {"id": bound["id"]})).structured_content == (
                await console("environments", {"id": bound["id"]}))
            resolved = (await server.call_tool("workflow_environment_resolve", selected)).structured_content
            assert resolved == await console("environment-resolve", selected)
            assert resolved == await command("environment", "resolve", bound["id"], eid, *base[1:])
            assert resolved["run_settings"] == preview["run_settings"]
            inspect = {**selected, "review_only": True}
            checked = await command("environment", "resolve", bound["id"], eid, *base[1:], "--review-only")
            assert checked == {**resolved, "review_only": True, "saved_revision": bound["revision"],
                               "stale": False, "can_reuse": True}
            assert checked == await console("environment-resolve", inspect)
            assert checked == (await server.call_tool("workflow_environment_resolve", inspect)).structured_content
            assert await command("preflight", *base, "--settings", str(settings)) == preview
            assert await command("run-config", *base, "--environment", eid) == config
            assert (await server.call_tool("workflow_preflight", selected)).structured_content == preview
            assert await command("preflight", *base, "--environment", eid) == preview
            replay = (*base, "--environment", eid, "--review-token", preview["review_token"],
                      "--request-id", "ship-named")
            submitted = await command("run", *replay)
            assert (await command("status", submitted["id"], "--wait"))["state"] == "succeeded"
            cleared = await command("environment", "default", *base, "--clear", "--environment-revision", "1",
                                    "--request-id", "env-clear")
            assert cleared["default_environment_id"] is None
            restored = await command("environment", "default", bound["id"], eid, *base[1:],
                                     "--environment-revision", "2", "--request-id", "env-default")
            assert restored["default_environment_id"] == eid
            deleted = await console("environment-delete", {**selected, "environment_revision": 3,
                                                            "request_id": "env-delete"})
            assert deleted["environments"] == [] and deleted["default_environment_id"] is None
            assert (await command("run", *replay))["id"] == submitted["id"]
            assert (await command("get", bound["id"])) == bound

            groups = await command("group", "list")
            assert groups == await console("groups", {})
            args = ("--workflow", bound["id"], "--revision", str(groups["revision"]), "--request-id", "group-once")
            created = await command("group", "create", "构建交付", *args)
            group_id = created["group_id"]
            assert created["groups"] == [{"id": group_id, "name": "构建交付", "count": 1}]
            assert (await command("group", "create", "构建交付", *args))["group_id"] == group_id
            matched = await command("list", "--query", "交付")
            assert matched["total"] == 1 and matched["workflows"][0]["id"] == bound["id"]
            grouped = await console("get", {"id": bound["id"]})
            assert grouped["group_id"] == group_id and grouped["revision"] == bound["revision"]
            renamed = (await server.call_tool("workflow_group_rename", {
                "group_id": group_id, "name": "发布", "expected_revision": created["revision"],
                "request_id": "rename-group",
            })).structured_content
            assert (await console("get", {"id": bound["id"]}))["group_name"] == "发布"
            dissolved = await console("group-dissolve", {"group_id": group_id, "expected_revision": renamed["revision"],
                                                          "request_id": "dissolve-group"})
            assert dissolved["groups"] == []
            assert (await command("get", bound["id"])) == bound
            assert (await command("status", temporary["id"]))["id"] == temporary["id"]
    finally:
        try:
            if manager.returncode is None and await client.healthy(client.info()):
                await client.call("server.stop")
        finally:
            try:
                await asyncio.wait_for(manager.wait(), 12)
            except TimeoutError:
                manager.kill()
                await manager.wait()

async def test_changing_project_never_adopts_a_replaced_device(tmp_path):
    manager = Manager(tmp_path / "manager")
    call = manager.dispatch
    try:
        doc = {"format": "remote-mng.workflow", "version": 1, "name": "Bound roles", "description": "",
               "roles": [{"key": "device", "label": "设备", "kind": "device"},
                         {"key": "project", "label": "项目", "kind": "workspace"}],
               "requires": [], "steps": [{"id": "gate", "kind": "confirm", "role": "", "label": "确认",
                                          "action": "", "needs": [], "when": "success"}]}
        await call("target.put", {"name": "board", "config": {"host": "127.0.0.1"}})
        record = await call("workflow.save", {"definition": doc})
        bindings = {"device": "board", "project": str(tmp_path)}
        args = {"id": record["id"], "revision": record["revision"], "bindings": bindings}
        bound = await call("workflow.bind", args)
        first = bound["binding_generations"]["device"]
        await call("target.put", {"name": "board", "config": {"host": "127.0.0.2"}})
        current = manager.lifecycle.current("board")
        assert current != first
        args.update(revision=bound["revision"], bindings={**bindings, "project": str(manager.config.home)})
        for review in ({}, {"expected_target_generations": {"device": first}}):
            with pytest.raises(RemoteError, match="设备身份") as rejected:
                await call("workflow.bind", {**args, **review})
            assert rejected.value.code == "target_binding_changed"
        updated = await call("workflow.bind", {**args, "expected_target_generations": {"device": current}})
        assert updated["binding_generations"]["device"] == current and updated["revision"] > bound["revision"]
    finally:
        await manager.close()


async def test_workflow_mcp_annotations_distinguish_reads_from_mutations(tmp_path):
    server = mcp_server.create_server(tmp_path)
    tools = {tool.name: tool.annotations for tool in await server.list_tools() if tool.name.startswith("workflow_")}
    assert {name for name, hints in tools.items() if hints.read_only_hint} == {
        "workflow_list", "workflow_get", "workflow_export", "workflow_import_preview", "workflow_preflight",
        "workflow_change_get", "workflow_validate", "workflow_request_get", "workflow_runs", "workflow_status", "workflow_run_config", "workflow_groups",
        "workflow_draft", "workflow_report", "workflow_recent", "workflow_environments", "workflow_environment_resolve",
    }
    assert {name for name, hints in tools.items() if hints.destructive_hint} == {
        "workflow_save", "workflow_bind", "workflow_delete", "workflow_import", "workflow_run", "workflow_approve",
        "workflow_select_file", "workflow_resolve_conflict", "workflow_retry", "workflow_stop",
        "workflow_group_create", "workflow_group_rename", "workflow_group_move", "workflow_group_dissolve",
        "workflow_environment_save", "workflow_environment_default", "workflow_environment_delete",
    }


async def test_cli_mcp_and_concurrent_creates_assign_unique_task_names_before_binding(tmp_path, monkeypatch):
    manager = Manager(tmp_path / "state")
    manager.config.put("board", {"host": "loopback.invalid"})
    generation = manager.target_check_binding("board")["target_generation"]
    body = {"format": "remote-mng.workflow", "version": 2, "description": "", "requires": [],
            "roles": [{"key": "unit", "label": "设备", "kind": "device"}],
            "steps": [{"id": "run", "kind": "remote", "role": "unit", "label": "查询",
                       "needs": [], "when": "success", "timeout": 120, "action": "uname -a"}]}

    async def call(client, method, params):
        return await manager.dispatch(method, params)

    monkeypatch.setattr(Client, "call", call)
    source = tmp_path / "new.json"
    source.write_text(json.dumps(body), encoding="utf-8")
    parser = cli.build_parser()

    async def command(*args):
        return await cli.dispatch(parser.parse_args(["--json", "--home", str(manager.config.home), "workflow",
                                                    *args, "--file", str(source)]))

    try:
        assert (await command("validate"))["name"] == "uname"
        options = ("save", "--request-id", "first", "--binding", "unit=board", "--expected-generation", "unit=" + generation)
        first = await command(*options)
        assert first["name"] == "uname" and first["bindings"] == {"unit": "board"}
        second = {**body, "steps": [{**body["steps"][0], "action": "uname -r"}]}
        server = mcp_server.create_server(manager.config.home)
        result = await server.call_tool("workflow_save", {"definition": second, "request_id": "second"})
        assert not result.is_error
        saved = json.loads(result.content[0].text)
        assert saved["name"] == saved["definition"]["name"] == "uname · 2"
        again = await command(*options)
        assert again["duplicate"] and again["id"] == first["id"]
        created = await asyncio.gather(*(manager.dispatch("workflow.save", {
            "definition": body, "request_id": f"parallel-{i}"}) for i in range(6)))
        assert {row["name"] for row in created} == {f"uname · {i}" for i in range(3, 9)}
        for rid, code in [("first", "request_conflict"), ("explicit", "workflow_name_conflict")]:
            with pytest.raises(RemoteError) as blocked:
                await manager.dispatch("workflow.save", {"definition": {**body, "name": "uname"}, "request_id": rid})
            assert blocked.value.code == code
        with pytest.raises(RemoteError):
            await manager.dispatch("workflow.save", {"definition": body, "id": first["id"], "revision": 1})
        assert "name" not in body and (await manager.dispatch("workflow.list"))["total"] == 8
        assert manager.workflows.runner.list()["total"] == 0
    finally:
        await manager.close()


async def test_review_definition_and_find_original_change_without_replaying(tmp_path, monkeypatch):
    import io
    from remote_mng.workflow_cli import dispatch

    manager = Manager(tmp_path)
    definition = {"version": 2, "format": "remote-mng.workflow", "name": "验证记录", "description": "",
                  "requires": [], "roles": [], "steps": [{"id": "report", "kind": "report",
                  "role": "", "label": "生成报告", "needs": [], "when": "success"}]}

    class Local:
        call = manager.dispatch

    async def cli_action(*argv):
        args = cli.build_parser().parse_args(["workflow", *argv])
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(definition, ensure_ascii=False)))
        return await dispatch(Local(), args)

    try:
        assert (await cli_action("validate", "--file", "-"))["valid"]
        assert (await manager.dispatch("workflow.list"))["total"] == 0
        result = await cli_action("save", "--file", "-", "--request-id", "install")
        await manager.dispatch("workflow.delete", {"id": result["id"], "revision": 1, "request_id": "delete"})
        assert (await cli_action("change-get", "--request-id", "install")) == {
            "state": "recorded", "scope": "library", "request_id": "install",
            "workflow_id": result["id"], "revision": 1}
        with pytest.raises(RemoteError) as rejected:
            await cli_action("change-get", "--scope", "group", "--request-id", "install")
        assert rejected.value.code == "workflow_change_not_found"
        assert (await manager.dispatch("workflow.list"))["total"] == 0
    finally:
        await manager.close()


async def test_workflow_maintenance_only_allows_library_and_receipt_reads(tmp_path):
    manager = Manager(tmp_path)
    try:
        manager.maintenance = True
        assert (await manager.dispatch("workflow.list"))["total"] == 0
        assert (await manager.dispatch("workflow.runs"))["total"] == 0
        for action, params, code in (
            ("get", {"id": "missing"}, "workflow_not_found"),
            ("status", {"run_id": "missing"}, "workflow_run_not_found"),
            ("request-get", {"id": "missing", "request_id": "original"}, "workflow_run_not_found"),
        ):
            with pytest.raises(RemoteError) as rejected:
                await manager.dispatch(f"workflow.{action}", params)
            assert rejected.value.code == code
        for action in ("export", "import-preview", "preflight", "run-config", "save", "bind", "import", "run", "approve",
                       "select-file", "resolve-conflict", "retry", "stop", "group-create", "group-move",
                       "group-rename", "group-dissolve", "environment-save", "environment-default",
                       "environment-delete", "environment-resolve"):
            with pytest.raises(RemoteError) as rejected:
                await manager.dispatch(f"workflow.{action}")
            assert rejected.value.code == "update_in_progress"
    finally:
        await manager.close()

"""The console and Agents operate on the same bounded evidence with no implicit I/O."""
# ruff: noqa: F811 -- pytest injects fixtures by name.
import json

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from remote_mng import agent_intents, cli, mcp_server, terminal_output
from remote_mng.client import Client
from remote_mng.dashboard import install_dashboard
from remote_mng.errors import RemoteError
from test_console_api import TOKEN, headers, OTHER_TAB
from test_shared_terminal_cli import workbench  # noqa: F401
from test_workflow_runner import definition, step, WORK, wait_run


async def test_blocks_never_send_input_or_forge_evidence(workbench):
    mgr, session, connections = workbench
    first = await session("run", "board", "pwd", "--request-id", "first")
    second = await session("run", "board", "pwd", "--request-id", "second")
    sid, rid = first["session_id"], first["id"]
    # SQLite 3.42 parses this JSON decimal one ULP below Python's float.
    # A page must never repeat its anchor, nor compare a block to itself.
    mgr.store.update(rid, created_at=1798215694.5499701)
    mgr.store.update(second["id"], created_at=1798215695.5499701)
    writes = list(connections[0].writes)
    first_page = await cli.dispatch(cli.build_parser().parse_args(["terminal", "blocks", sid, "--limit", "1"]))
    assert first_page["before"] == second["id"]
    older = await mgr.dispatch("terminal.blocks", {"session_id": sid, "before": first_page["before"]})
    item, = older["blocks"]
    assert item["actor"] == {"kind": "agent", "name": "Claude Code"}
    assert item["exit_code"] == 0 and item["command"] == "pwd" and item["id"] == rid
    assert item["output_range"] == first["output_range"]
    diff = await mgr.dispatch("terminal.compare", {"session_id": sid, "block": second["id"]})
    assert diff["baseline"] == rid and diff["equal"] and not diff["incomplete"]
    with pytest.raises(RemoteError) as no_previous:
        await mgr.dispatch("terminal.compare", {"session_id": sid, "block": rid})
    assert no_previous.value.code == "no_baseline"
    refs = {"session_id": sid, "ids": [rid]}
    mgr.store.append(sid, "UNRELATED OUTPUT\r\n")
    prepared = await agent_intents.prepare(mgr, "terminal", "解释一下", refs)
    assert "actual echo" in prepared["context"] and "UNRELATED" not in prepared["context"]
    assert second["id"] not in prepared["context"]
    assert sid not in prepared["context"] and "Claude Code" not in prepared["context"]
    assert "target" not in prepared["context"] and "cursor" not in prepared["context"]
    with pytest.raises(RemoteError):
        await agent_intents.prepare(mgr, "terminal", "解释一下", {**refs, "selection": "forged"})
    event_page = await mgr.dispatch("terminal.timeline", {"session_id": sid})
    assert rid in str(event_page) and "control_token" not in str(event_page) and "pwd" not in str(event_page)
    mgr.store.update(rid, state="unknown", tracking=True)
    item, = (await mgr.dispatch("terminal.context", refs))["blocks"]
    assert item["output"] is None and item["incomplete"] and item["exit_code"] is None and item["tracking"]
    mgr.store.update(rid, sensitive=True)
    assert (await mgr.dispatch("terminal.blocks", {"session_id": sid}))["blocks"][-1]["hidden"]
    with pytest.raises(RemoteError, match="敏感"):
        await mgr.dispatch("terminal.context", refs)
    assert len(connections) == 1 and connections[0].writes == writes


def archived(mgr, text, name="archive"):
    mgr.store.put({"kind": "session", "id": name, "state": "closed", "target": "board"})
    mgr.store.append(name, text)
    return {"session_id": name}


async def test_output_cursor_privacy_filter_and_utf8(workbench):
    mgr, _, connections = workbench
    log = ("01 中文\n\x1b[33mWARNING\x1b[0m\nskip\nlast\n\x1b]52;c;clipboard\nCLIPPED\x07\n"
           "-----BEGIN PRIVATE KEY-----\nhidden_fixture\n-----END PRIVATE KEY-----\n"
           "token=synthetic\n密码：不公开\n结束")
    base = archived(mgr, log)
    async def read(**fields):
        return await mgr.dispatch("terminal.output", {**base, **fields})

    all_lines = await read()
    assert all_lines["masked"] and all_lines["next_offset"] == len(log.encode())
    for secret in ("synthetic", "不公开", "clipboard", "CLIPPED", "hidden_fixture", "\x1b"):
        assert secret not in json.dumps(all_lines, ensure_ascii=False)
    matches = await read(query="warn(ing)?", exclude="skip", regex=True, context=1)
    assert [row["text"] for row in matches["lines"]] == ["01 中文", "WARNING"]
    assert matches["matches"] == 1 and matches["lines"][-1]["offset"] == len("01 中文\n".encode())
    assert (await read(query="warn", case_sensitive=True))["matches"] == 0
    assert [row["text"] for row in (await read(tail=True, limit=1))["lines"]] == ["结束"]
    offset, result = 0, []
    for _ in range(16):
        response = await read(offset=offset, limit=2)
        result.extend(response["lines"])
        assert response["next_offset"] > offset
        offset = response["next_offset"]
        if not response["has_more"]:
            break
    assert result == all_lines["lines"]
    for params in ({"regex": True, "query": "["}, {"limit": True}, {"tail": 1},
                   {"offset": 1, "tail": True}, {"query": "x{99999999}", "regex": True},
                   {"offset": offset + 1}, {"query": "a\x00"}, {"context": 9}, {"unknown": "flag"}):
        with pytest.raises(RemoteError, match=".") as failure:
            await read(**params)
        assert failure.value.code == "invalid_params"
    assert connections == []


async def test_pages_and_rotation_do_not_bleed_into_the_next_block(workbench, monkeypatch):
    mgr, _, _ = workbench
    log = ("设备启动正常\n" * 20000) + "尾部\n"
    base = archived(mgr, log)
    page = await mgr.dispatch("terminal.output", {**base, "query": "尾部"})
    assert page["has_more"] and not page["matches"]
    while page["has_more"]:
        page = await mgr.dispatch("terminal.output", {**base, "offset": page["next_offset"], "query": "尾部"})
    assert page["matches"] == 1
    cursor = page["lines"][0]["offset"]
    assert cursor == len(log.encode()) - len("尾部\n".encode())
    tail = await mgr.dispatch("terminal.output", {**base, "tail": True, "limit": 1})
    assert tail["lines"] == [{k: v for k, v in page["lines"][0].items() if k != "hits"}]
    assert page["lines"][0]["hits"] == [[0, 2]]
    for i in (1, 2):
        mgr.store.put({**base, "id": f"cmd{i}", "kind": "session_exec", "sensitive": False,
                       "command": "show", "state": "succeeded", "outcome": "shell_command_completed",
                       "output_range": {"start": 0, "end": 11}, "exit_code": 0})
    mark = {**base, "offset": cursor}
    for _ in range(2):
        assert (await mgr.dispatch("terminal.mark", mark))["bookmarks"] == [cursor]
    monkeypatch.setenv("RMG_MAX_LOG_BYTES", "64")
    mgr.store.append(base["session_id"], "NEWER\n" * 25)
    clipped = await mgr.dispatch("terminal.output", {**base, "block": "cmd1"})
    assert clipped["gap"] and clipped["lines"] == [] and clipped["next_offset"] == 11
    comparison = await mgr.dispatch("terminal.compare", {**base, "block": "cmd1", "baseline": "cmd2"})
    assert comparison["incomplete"] and comparison["equal"] is None
    with pytest.raises(RemoteError):
        await mgr.dispatch("terminal.mark", mark)
    assert (await mgr.dispatch("terminal.mark", {**mark, "remove": True}))["bookmarks"] == []
    other = archived(mgr, "safe", "other")
    with pytest.raises(RemoteError, match="不匹配"):
        await mgr.dispatch("terminal.output", {**other, "block": "cmd1"})


@pytest.mark.parametrize("compact", [True, False])
async def test_mcp_http_and_cli_share_the_manager(workbench, monkeypatch, tmp_path, compact):
    mgr, _, connections = workbench
    base = archived(mgr, "ready\n")
    async def call(self, method, params):
        return await mgr.dispatch(method, params)
    monkeypatch.setattr(Client, "call", call)
    server = mcp_server.create_server(tmp_path, compact=compact)
    tools = {tool.name: tool for tool in await server.list_tools()}
    for name in ("blocks", "context", "compare", "output", "timeline", "guide", "mark"):
        assert bool(tools["terminal_" + name].annotations.read_only_hint) == (name != "mark")
    response = await server.call_tool("terminal_output", base)
    parsed = cli.build_parser().parse_args(["--json", "terminal", "output", base["session_id"]])
    value = await cli.dispatch(parsed)
    assert response.structured_content == value
    back = await server.call_tool("terminal_output", {**base, "before_offset": value["end"]})
    parsed = cli.build_parser().parse_args(["terminal", "output", base["session_id"], "--before-offset", str(value["end"])])
    assert back.structured_content == await cli.dispatch(parsed) == value
    app = web.Application()
    install_dashboard(app, mgr, TOKEN, lambda: {})
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        path = "/ui/api/terminal/output"
        assert (await client.post(path, json=base)).status in (401, 403)
        response = await client.post(path, json=base, headers=headers(client))
        assert (await response.json())["result"] == value
    assert connections == []


async def test_framed_console_command_is_bound_to_the_current_owner_and_request(workbench):
    mgr, session, connections = workbench
    first = await session("run", "board", "pwd", "--request-id", "agent")
    sid = first["session_id"]
    app = web.Application()
    install_dashboard(app, mgr, TOKEN, lambda: {})
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        root = "/ui/api/sessions/" + sid + "/"
        async def post(path, params, **options):
            return await (await client.post(root + path, headers=headers(client, **options), json=params)).json()
        claim = await post("claim", {"force": True})
        epoch = claim["result"]["control_changed_at"]
        request = {"expected_control_changed_at": epoch, "request_id": "command", "command": "echo first\npwd"}
        assert not (await post("exec", request, tab=OTHER_TAB))["ok"]
        assert not (await post("exec", {**request, "expected_control_changed_at": epoch - 1}))["ok"]
        assert not (await post("exec", {**request, "command": "echo token=synthetic"}))["ok"]
        receipt = await post("exec", request)
        assert receipt["ok"] and receipt["result"]["exit_code"] == 0
        assert await post("exec", request) == receipt
        get = await client.get(root + "commands/command", headers=headers(client))
        assert await get.json() == receipt
        view = await mgr.dispatch("terminal.blocks", {"session_id": sid})
        assert view["blocks"][0]["actor"]["kind"] == "console"
        events = (await mgr.session_observe(sid))["events"]
        human = next(e for e in events if e["kind"] == "input" and e.get("request_id") == "command")
        assert human["command_receipt"] == receipt["result"]
        assert "command" not in human and "command_text" not in human and "echo first" not in str(human)
        assert sum("echo first" in text for text in connections[0].writes) == 1


async def test_guide_uses_the_reviewed_definition_and_frozen_execution(workbench, tmp_path):
    mgr, _, _ = workbench
    doc = definition(step("build", "local", "echo example-not-shared"), roles=[WORK])
    saved = await mgr.dispatch("workflow.save", {"definition": doc})
    guide = await mgr.dispatch("terminal.guide", {"workflow_id": saved["id"]})
    assert "build" in guide["markdown"] and "example-not-shared" not in str(guide)
    runner = mgr.workflows.runner
    active = await runner.start(saved["id"], doc, {"project": str(tmp_path)}, {}, "r1", saved["revision"])
    await wait_run(runner, active["id"])
    result = await mgr.dispatch("terminal.guide", {"run_id": active["id"]})
    assert result["timeline"][0]["state"] == "succeeded" and result["handoffs"] == []
    assert result["test_verdict"] == "not_evaluated"
    assert str(tmp_path) not in result["markdown"]
    assert terminal_output.NOTICE


@pytest.mark.parametrize(("opener","closer"), [
    ("\x1b]52;c;", "\x07"), ("\x90", "\x9c"), ("\x1bP", "\x1b\\"),
    ("-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----"),
])
async def test_random_seek_inside_large_hidden_payload(workbench, opener, closer):
    mgr, _, _ = workbench
    # The delimiter crosses a checkpoint. Neither start nor end fits in the
    # page, and searching for the hidden contents must not be an oracle.
    begin = "a" * (65536 - 1) + opener + "\n"
    secret = "hidden-fixture-value\n" * 24000
    base = archived(mgr, begin + secret + closer + "\n正常显示\n")
    middle = len(begin.encode()) + 180000
    hidden = await mgr.dispatch("terminal.output", {**base, "query": "hidden-fixture", "offset": middle})
    assert not hidden["matches"] and hidden["has_more"]
    tail = await mgr.dispatch("terminal.output", {**base, "tail": True, "limit": 6})
    assert "hidden-fixture" not in str(tail) and tail["lines"][-1]["text"] == "正常显示"
    assert tail["lines"][-1]["offset"] == len((begin + secret + closer + "\n").encode())
    assert "hidden-fixture" not in repr(mgr.terminal_evidence.checkpoints._pages)


async def test_output_protects_short_credentials_without_masking_directory_creation(workbench):
    mgr, _, _ = workbench
    base = archived(mgr, "helper -p do-not-expose\nmkdir -p /tmp/test-output\ncurl -u dev:sample-only\n")
    page = await mgr.dispatch("terminal.output", base)
    assert page["masked"]
    assert [line["text"] for line in page["lines"]] == ["[已隐藏]", "mkdir -p /tmp/test-output", "[已隐藏]"]


async def test_output_reverse_pages_use_original_bytes_and_clipped_matches(workbench):
    mgr, _, _ = workbench
    lines = [f"第 {i:05} 行 设备 ✅ " + "中" * 310 for i in range(480)]
    base = archived(mgr, "\r\n".join(lines))

    async def read(**params):
        return await mgr.dispatch("terminal.output", {**base, **params})

    page = await read(tail=True)
    observed = []
    while True:
        observed[:0] = [row["text"] for row in page["lines"]]
        before = page["previous_offset"]
        if before is None:
            assert not page["earlier"]
            break
        assert 0 < before < page["next_offset"]
        page = await read(before_offset=before)
        assert page["has_more"] and page["next_offset"] == before
    assert observed == lines
    for params in ({"offset": 0}, {"tail": True}, {"before_offset": True}, {"before_offset": -1}):
        with pytest.raises(RemoteError, match="."):
            await read(**{"before_offset": 0, **params})

    samples = "🟢正常 ERROR 版本 ERROR\n" + "x" * 6000 + "必要信息\n"
    base = archived(mgr, samples, "matches")
    page = await read(query="版本|error|必要", regex=True)
    assert page["matches"] == 2 and page["clipped"]
    row, long = page["lines"]
    assert [row["text"][a:b] for a, b in row["hits"]] == ["ERROR", "版本", "ERROR"]
    assert long["clipped"] and long["text"].startswith("…") and long["text"].endswith("必要信息")
    assert long["offset"] == len((row["text"] + "\n").encode())
    assert [long["text"][a:b] for a, b in long["hits"]] == ["必要"]


@pytest.mark.parametrize(("opener", "closer"), [
    ("\x1b]52;c;", "\x07"), ("-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----"),
])
async def test_selected_block_inherits_redaction_but_never_neighboring_text(workbench, opener, closer):
    mgr, _, _ = workbench
    prefix = "unselected\n" + opener + "\n" + "masked\n" * 13500
    target = "not-for-sharing\n" + closer + "\n本次回读\n"
    base = archived(mgr, prefix + target + "another-block\n")
    start = len(prefix.encode())
    mgr.store.put({**base, "id": "cmd", "kind": "session_exec", "sensitive": False, "command": "check",
                   "state": "succeeded", "outcome": "shell_command_completed", "exit_code": 0,
                   "output_range": {"start": start, "end": start + len(target.encode())}})
    result = await mgr.dispatch("terminal.context", {**base, "ids": ["cmd"]})
    item = result["blocks"][0]
    assert item["incomplete"] and "本次回读" in item["output"]
    assert not any(text in item["output"] for text in ("not-for-sharing", "unselected", "another-block"))
    assert not (await mgr.dispatch("terminal.output", {**base, "block": "cmd", "query": "not-for-sharing"}))["matches"]


async def test_bell_on_a_later_page_keeps_earlier_evidence(workbench):
    mgr, _, _ = workbench
    previous = "ok\n" * 36000
    base = archived(mgr, previous + "检测未通过\n提示音\x07\n完成\n")
    result = await mgr.dispatch("terminal.output", {**base, "offset": len(previous), "query": "未通过"})
    assert result["matches"] == 1 and result["lines"][0]["offset"] == len(previous)

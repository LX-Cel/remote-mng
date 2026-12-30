"""Shared terminal discovery remains complete across history and caller changes."""
import asyncio
from unittest.mock import AsyncMock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from remote_mng.core import Manager
from remote_mng.dashboard import install_dashboard
from remote_mng.errors import RemoteError
from remote_mng.session_identity import cli_source, session_source
from remote_mng.store import Store


class Terminal:
    def __init__(self):
        self.queue = asyncio.Queue()
        self.closed = False

    async def read(self, size):
        value = await self.queue.get()
        if isinstance(value, Exception):
            raise value
        return value

    async def write(self, data):
        pass

    async def close(self):
        self.closed = True
        self.queue.put_nowait("")


@pytest.fixture
async def manager(tmp_path, monkeypatch):
    current = Manager(tmp_path / "state")
    current.config.put("lab", {"protocol": "ssh", "host": "example.invalid"})
    monkeypatch.setattr("remote_mng.transports.open_terminal", AsyncMock(side_effect=lambda *a, **k: Terminal()))
    yield current
    await current.close()


async def test_session_titles_and_search_follow_device_rename_without_rebinding_history(manager):
    first = await manager.session_open("lab")
    binding = manager.target_check_binding("lab")
    manager.lifecycle.names.rename("lab", {"display_name": "样机 Alpha",
        "expected_target_generation": binding["target_generation"]})
    current = manager.session_get(first["id"])
    assert current["target"] == "lab" and current["target_display_name"] == "样机 Alpha"
    assert manager.target_check_binding("lab") == binding
    assert manager.session_page(query="样机 alpha")["active"][0]["id"] == first["id"]
    assert manager.session_page(query="lab")["matched_active"] == 1
    manager.store.put({"id":"different-generation", "kind":"session", "target":"lab",
                       "target_generation":"older-board", "state":"closed"})
    assert manager.session_page(query="样机")["matched_history"] == 0
    assert not manager.session_get("different-generation").get("target_display_name")
    manager.lifecycle.names.rename("lab", {"display_name": "lab",
        "expected_target_generation": binding["target_generation"]})
    assert not manager.session_get(first["id"]).get("target_display_name")
    assert manager.session_page(query="样机")["matched_active"] == 0


async def test_session_http_page_keeps_all_active_and_searches_entire_history(manager):
    first = await manager.session_open("lab", source={"kind": "agent", "id": "agent-a", "name": "编译验证"})
    second = await manager.session_open("lab", source={"kind": "agent", "id": "agent-b", "name": "设备调试"})
    for index in range(151):
        manager.store.put({"id": f"history-{index}", "kind": "session", "target": "lab", "state": "closed",
                           "reason": "local_manager_restarted"})
    expected = manager.session_page()
    assert {record["id"] for record in expected["active"]} == {first["id"], second["id"]}
    assert expected["active_total"] == 2
    assert expected["history_total"] == 151
    assert len(expected["history"]) == 25
    assert expected["next_offset"] == 25
    assert len(manager.session_list()) == 153
    assert (await manager.dispatch("session.page", {"query": "agent-a"}))["matched_active"] == 1

    app = web.Application()
    access = "test-access-" + "a" * 40
    install_dashboard(app, manager, access, lambda: {"version": "test"})
    async with TestClient(TestServer(app, host="127.0.0.1")) as client:
        headers = {"Authorization": "Bearer " + access}
        response = await client.get("/ui/api/sessions", headers=headers)
        page = (await response.json())["result"]
        assert {record["id"] for record in page["active"]} == {first["id"], second["id"]}
        assert page["history_total"] == 151
        response = await client.get("/ui/api/sessions?query=history-0", headers=headers)
        page = (await response.json())["result"]
        assert page["matched_history"] == 1
        assert page["history"][0]["id"] == "history-0"
        response = await client.get("/ui/api/sessions?offset=150", headers=headers)
        page = (await response.json())["result"]
        assert len(page["history"]) == 1
        assert page["next_offset"] is None
        assert (await client.get("/ui/api/sessions?offset=-1", headers=headers)).status == 400


async def test_source_is_distinct_from_control_authorization_and_creator_is_preserved(manager):
    creator = {"kind": "agent", "id": "agent-a", "name": "编译验证"}
    opened = await manager.session_open("lab", source=creator)
    other = {"kind": "agent", "id": "agent-b", "name": "设备调试"}
    with pytest.raises(RemoteError, match="Another controller"):
        await manager.session_claim(opened["id"], source=other)
    await manager.session_release(opened["id"], opened["control_token"])
    claimed = await manager.session_claim(opened["id"], source=other)
    assert claimed["created_by"] == creator
    assert claimed["controller_source"] == other
    with pytest.raises(RemoteError, match="Claim this session"):
        await manager.session_write(opened["id"], "old input", opened["control_token"])
    await manager.session_release(opened["id"], claimed["control_token"])
    human = await manager.session_claim(opened["id"], source=cli_source(interactive=True))
    assert human["controller_source"]["kind"] == "cli"
    assert human["created_by"] == creator
    await manager.session_release(opened["id"], human["control_token"])
    await manager.session_claim(opened["id"], controller="developer:browser-page-0001", lease_seconds=5,
                                source={"kind": "console", "id": "browser-owner"})
    manager.sessions[opened["id"]].control_expires_at = 0
    assert manager.session_page(query="browser-owner")["matched_active"] == 0
    assert manager.session_page(query="agent-a")["active"][0]["control_state"] == "developer_hold"


async def test_source_metadata_keeps_older_open_request_receipts_readable(manager):
    opened = await manager.session_open("lab", request_id="previous-agent-request")
    retried = await manager.session_open("lab", request_id="previous-agent-request",
                                         source={"kind": "agent", "id": "new-client-label"})
    assert retried["id"] == opened["id"]
    assert retried["created_by"]["kind"] == "unknown"
    assert len(manager.sessions) == 1


async def test_read_failure_records_disconnect_details_and_update_reason_survives_close(manager):
    opened = await manager.session_open("lab")
    session = manager.sessions[opened["id"]]
    session.terminal.queue.put_nowait(RemoteError("timeout", "Terminal read timed out"))
    await session.pump
    record = manager.session_get(opened["id"])
    assert record["state"] == "disconnected"
    assert record["disconnect"]["code"] == "timeout"
    assert record["disconnect"]["at"] > 0
    assert record["finished_at"] > 0

    opened = await manager.session_open("lab")
    detail = {"code": "update_shutdown", "at": 123, "update_id": "update-test", "message": "Updating"}
    manager.store.update(opened["id"], reason="update_shutdown", disconnect=detail)
    await manager.close_session_resources(manager.sessions[opened["id"]], action="update")
    assert manager.session_get(opened["id"])["disconnect"] == detail


async def test_connection_finishing_after_update_freeze_is_closed(manager, monkeypatch):
    opening = asyncio.Event()
    finish = asyncio.Event()
    terminal = Terminal()

    async def connect(*args, **kwargs):
        opening.set()
        await finish.wait()
        return terminal

    monkeypatch.setattr("remote_mng.transports.open_terminal", connect)
    task = asyncio.create_task(manager.session_open("lab", request_id="during-update"))
    await opening.wait()
    manager.maintenance = True
    finish.set()
    with pytest.raises(RemoteError) as error:
        await task
    assert error.value.code == "update_in_progress"
    assert "open_outcome" not in error.value.details
    assert manager.operation_request_get("during-update")["state"] == "unknown"
    assert terminal.closed
    assert manager.sessions == {}


def test_cli_source_reuses_explicit_or_environment_identity(monkeypatch):
    monkeypatch.setenv("RMG_CLIENT_ID", "conversation-one")
    monkeypatch.setenv("RMG_CLIENT_NAME", "环境调试")
    assert cli_source() == cli_source()
    assert cli_source()["id"] == "conversation-one"
    assert cli_source("another", "构建")["id"] == "another"
    assert cli_source(interactive=True)["kind"] == "cli"
    with pytest.raises(RemoteError):
        cli_source("invalid id")


async def test_invalid_source_and_controller_return_validation_errors(manager):
    with pytest.raises(RemoteError) as source_error:
        session_source({"kind": []})
    assert source_error.value.code == "invalid_session_source"
    with pytest.raises(RemoteError) as controller_error:
        await manager.session_open("lab", controller=None)
    assert controller_error.value.code == "invalid_controller"


def test_restart_reconciles_old_closing_records_and_preserves_update_reason(tmp_path):
    database = Store(tmp_path)
    database.put({"id": "closing", "kind": "session", "state": "closing"})
    database.put({"id": "failed-close", "kind": "session", "state": "close_failed"})
    detail = {"code": "update_shutdown", "at": 123, "update_id": "update-example"}
    database.put({"id": "updating", "kind": "session", "state": "open", "disconnect": detail})
    database.close()
    database = Store(tmp_path)
    try:
        assert database.session_page([])["active_total"] == 0
        assert database.session_page([])["history_total"] == 3
        assert database.get("closing")["disconnect"]["code"] == "local_manager_restarted"
        assert database.get("updating")["disconnect"] == detail
        assert database.get("updating")["reason"] == "update_shutdown"
    finally:
        database.close()

"""Exercise packet loss on the original connection, not on a fresh TCP probe."""

import asyncio
import socket
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import pytest

from remote_mng import runtime, transports
from remote_mng.core import Manager
from remote_mng.errors import RemoteError
from remote_mng.transports import open_terminal
from test_console_api import OTHER_TAB, headers, post, real_console, reviewed_open  # noqa: F401
from test_transports import ssh_target, telnet_target  # noqa: F401


async def test_terminal_stream_is_scoped_ordered_and_shares_receipts(real_console):  # noqa: F811
    client, manager, target = real_console
    manager.config.put("lab", target)
    console = (client, manager)
    response = await post(console, "sessions/open", {**reviewed_open(manager, "stream-open"), "shared": True})
    opened = (await response.json())["result"]
    sid = opened["id"]
    path = f"sessions/{sid}/live"
    origin = headers(client)["Origin"]

    async def grant(**kw):
        token = await post(console, path, **kw)
        assert token.status == 200
        return ["rmg.terminal.v1", (await token.json())["result"]["ticket"]]

    url = "/ui/api/" + path
    protocols = await grant()
    assert (await client.post(url, json={}, headers={"Origin": origin})).status == 401
    for destination, supplied in (
        (url, None),
        (url, "https://invalid.example"),
        (url + "?id=other", origin),
        (url.replace(sid, "other"), origin),
    ):
        with pytest.raises(aiohttp.WSServerHandshakeError):
            await client.ws_connect(destination, protocols=protocols, origin=supplied)
    protocols = await grant()
    params = {
        "data": "stream-input\r",
        "request_id": "stream-1",
        "grid": [132, 31],
        "expected_control_changed_at": opened["control_changed_at"],
    }
    async with client.ws_connect(url, protocols=protocols, origin=origin) as ws:
        assert ws.protocol == "rmg.terminal.v1"
        with pytest.raises(aiohttp.WSServerHandshakeError):
            await client.ws_connect(url, protocols=protocols, origin=origin)
        await ws.send_json({"seq": 1, "kind": "observe", "offset": 0, "after_event": 0, "wait": 0})
        observed = (await ws.receive_json(timeout=3))["result"]
        assert observed["session"]["owned_by_requester"] and "control_token" not in observed["session"]
        read = {
            "seq": 2,
            "kind": "observe",
            "offset": observed["output"]["next_offset"],
            "after_event": observed["next_event"],
            "wait": 10,
        }
        await ws.send_json(read)
        await ws.send_json({"seq": 3, "kind": "input", "params": params})
        replies = [await ws.receive_json(timeout=3), await ws.receive_json(timeout=3)]
        assert {r["seq"] for r in replies} == {2, 3}
        receipt = next(r["result"] for r in replies if r["seq"] == 3)
        assert receipt["written"] and receipt["request_id"] == "stream-1"
        retry = await post(console, f"sessions/{sid}/input", params)
        assert (await retry.json())["result"] == receipt
        assert manager.session_get(sid)["input_generation"] == 1
        grid = manager.session_get(sid)
        assert (grid["cols"], grid["rows"]) == (132, 31)
        assert [
            e["kind"] for e in manager.collaboration.events(sid, 0) if e["kind"] in ("resize", "input")
        ] == ["resize", "input"]
        bad = await post(
            console, f"sessions/{sid}/input", {**params, "request_id": "bad-grid", "grid": [True, 25]}
        )
        assert (await bad.json())["error"]["details"]["business_input"] == "not_sent"
        replay = await post(console, f"sessions/{sid}/input", {**params, "grid": [42, 10]})
        assert (await replay.json())["error"]["code"] == "request_conflict"
        assert manager.session_get(sid)["cols"] == 132
        await ws.send_json({"seq": 4, "kind": "input", "params": {**params, "data": "different"}})
        assert (await ws.receive_json(timeout=3))["error"]["code"] == "request_conflict"
        manager.maintenance = True
        try:
            await ws.send_json({"seq": 5, "kind": "input", "params": {**params, "request_id": "second"}})
            assert (await ws.receive_json(timeout=3))["error"]["code"] == "update_in_progress"
        finally:
            manager.maintenance = False
        # The socket is still the same after this tab returns and reclaims
        # control. A queued frame from its first lease must not use the new one.
        prefix = f"sessions/{sid}/"
        old_lease = opened["control_changed_at"]
        released = await post(console, prefix + "release", {"expected_control_changed_at": old_lease})
        assert released.status == 200
        claimed = await post(console, prefix + "claim")
        new_lease = (await claimed.json())["result"]["control_changed_at"]
        assert new_lease > old_lease
        await ws.send_json({"seq": 6, "kind": "input", "params": {**params, "request_id": "stale-lease"}})
        rejected = (await ws.receive_json(timeout=3))["error"]
        assert rejected["code"] == "control_changed"
        assert rejected["details"]["business_input"] == "not_sent"
        assert manager.session_get(sid)["control_changed_at"] == new_lease
        # Same sequence twice closes the stream before processing the input.
        await ws.send_json(
            {
                "seq": 6,
                "kind": "input",
                "params": {**params, "request_id": "duplicate-seq", "expected_control_changed_at": new_lease},
            }
        )
        assert (await ws.receive(timeout=3)).type == aiohttp.WSMsgType.CLOSE
    async with client.ws_connect(url, protocols=await grant(tab=OTHER_TAB), origin=origin) as other:
        await other.send_json({"seq": 1, "kind": "input", "params": {**params, "request_id": "foreign"}})
        assert (await other.receive_json(timeout=3))["error"]["code"] == "control_required"
        await other.send_str('{"kind":"input","kind":"observe","seq":2,"params":{}}')
        assert (await other.receive(timeout=3)).type == aiohttp.WSMsgType.CLOSE
    assert manager.session_get(sid)["input_generation"] == 1
    assert manager.active_requests == 0


async def test_heartbeat_during_typing_preserves_lease_and_audit_without_an_extra_barrier(
    real_console,  # noqa: F811
    monkeypatch,
):
    client, manager, target = real_console
    manager.config.put("lab", target)
    console = (client, manager)
    response = await post(console, "sessions/open", {**reviewed_open(manager, "typing"), "shared": True})
    sid = (await response.json())["result"]["id"]
    epoch = manager.session_get(sid)["control_changed_at"]
    path = f"sessions/{sid}/"
    grant = await post(console, path + "live")
    prefix = (await grant.json())["result"]["input_prefix"]
    if not prefix:
        pytest.skip("The host SQLite build does not enable full WAL synchronization")
    session = manager.sessions[sid]
    before = manager.store.db.total_changes
    await manager.session_heartbeat(sid, session.token, lease_seconds=15)
    assert manager.store.db.total_changes == before
    assert sid in manager.collaboration.typing.pending
    monkeypatch.setattr("remote_mng.terminal_journal._IDLE", 30)
    await manager.collaboration.direct_input(sid, session.token, prefix + "-00", "a", epoch, live=True)
    before = manager.store.db.total_changes
    expires = session.control_expires_at
    result = await post(console, path + "heartbeat", {"expected_control_changed_at": epoch})
    assert result.status == 200
    assert session.control_expires_at > expires
    assert manager.session_get(sid)["control_changed_at"] == epoch
    assert manager.store.get(sid)["control_expires_at"] == session.control_expires_at
    audit = manager.store.list("console_audit")[0]
    assert audit["action"] == "session.heartbeat" and audit["resource_id"] == sid
    assert manager.store.db.total_changes == before


def test_stripped_windows_environment_recovers_only_the_current_account(monkeypatch):
    env = {}
    windows = SimpleNamespace(name="nt", environ=env, getlogin=lambda: "current-user")
    monkeypatch.setattr(runtime, "os", windows)
    assert runtime.ensure_windows_username()
    assert env == {"USERNAME": "current-user"}
    env.clear()
    env["USER"] = "existing"
    assert runtime.ensure_windows_username()
    assert env == {"USER": "existing"}

    def unavailable():
        raise OSError("unavailable")

    windows.getlogin = unavailable
    env.clear()
    assert not runtime.ensure_windows_username()
    assert not env
    windows.name = "posix"
    assert runtime.ensure_windows_username()
    assert not env


async def test_missing_local_login_never_leaves_an_ambiguous_open(real_console, monkeypatch):  # noqa: F811
    client, manager, target = real_console
    manager.config.put("lab", target)
    body = {**reviewed_open(manager, "no-local-user"), "shared": True}
    with monkeypatch.context() as patch:
        patch.setattr(transports, "ensure_windows_username", lambda: False)
        patch.setattr(transports.asyncssh, "connect", lambda *a, **kw: pytest.fail("SSH attempted"))
        result = await post((client, manager), "sessions/open", body)
    error = (await result.json())["error"]
    assert error["code"] == "local_username_unavailable"
    assert error["details"]["open_outcome"] == "not_started"
    lookup = await client.get("/ui/api/sessions/open/requests/no-local-user", headers=headers(client))
    assert (await lookup.json())["error"] == error
    assert not manager.sessions
    retry = await post((client, manager), "sessions/open", {**body, "request_id": "restored-user"})
    assert retry.status == 200 and len(manager.sessions) == 1


async def test_telnet_keepalive_uses_the_session_socket_without_sending_a_probe(telnet_target):  # noqa: F811
    terminal = await open_terminal(telnet_target, capture_bytes=True)
    try:
        sock = terminal.writer.transport.get_extra_info("socket")
        assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE)
        await terminal.write("静默后输入\r\n")
        async with asyncio.timeout(3):
            reply = ""
            while "\n" not in reply:
                part = await terminal.read(1)
                assert part
                reply += part
        assert reply.rstrip("\r\n") == "tester: 静默后输入"
    finally:
        await terminal.close()


async def test_idle_ssh_stays_usable_but_a_silent_link_expires(ssh_target, tmp_path, monkeypatch):  # noqa: F811
    target, _ = ssh_target
    monkeypatch.setattr("remote_mng.transports._TERMINAL_PROBE_INTERVAL", 0.2)
    manager = Manager(tmp_path / "manager")
    pause = asyncio.Event()
    done = asyncio.Event()
    writers = []

    async def relay(reader, writer):
        remote, upstream = await asyncio.open_connection("127.0.0.1", target["port"])
        writers.extend([writer, upstream])

        async def pipe(source, destination):
            try:
                while data := await source.read(65536):
                    if not pause.is_set():
                        destination.write(data)
                        await destination.drain()
            except ConnectionError:
                pass
            finally:
                destination.close()

        await asyncio.gather(pipe(reader, upstream), pipe(remote, writer))
        done.set()

    server = await asyncio.start_server(relay, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    hosts = Path(target["known_hosts"])
    hosts.write_text(hosts.read_text().replace(f":{target['port']} ", f":{port} "))
    try:
        manager.config.put("loop", {**target, "port": port})
        opened = await manager.session_open("loop", shared=True)
        sid = opened["id"]
        await manager.session_wait(sid, "ready>", timeout=3)
        cursor = manager.session_get(sid)["cursor"]
        # A healthy no-echo application may remain silent for many intervals.
        await asyncio.sleep(1.1)
        assert manager.session_get(sid)["state"] == "open"
        assert manager.session_get(sid)["cursor"] == cursor
        await manager.session_write(sid, "first", opened["control_token"], raw=True)
        assert (await manager.session_wait(sid, "first", offset=cursor, timeout=2))["matched"]
        pause.set()
        session = manager.live_session(sid)
        await manager.session_write(sid, "unconfirmed", opened["control_token"], raw=True)
        await asyncio.wait_for(asyncio.shield(session.pump), 3)
        ended = manager.session_get(sid)
        assert ended["state"] == "disconnected" and not ended["controlled"]
        assert ended["disconnect"]["code"] == "terminal_unresponsive"
        assert ended["disconnect"]["input_delivery"] == "unknown"
        with pytest.raises(RemoteError) as exc:
            await manager.session_write(sid, "late", opened["control_token"], raw=True)
        assert exc.value.code == "session_disconnected"
        page = await manager.session_observe(sid)
        assert "unconfirmed" not in page["output"]["data"]
        assert page["events"][-1]["kind"] == "disconnect"
        assert page["events"][-1]["outcome"] == "terminal_unresponsive"
    finally:
        server.close()
        await server.wait_closed()
        for writer in writers:
            writer.close()
        await manager.close()
        if writers:
            await asyncio.wait_for(done.wait(), 3)

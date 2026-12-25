"""Typing latency must not introduce retries or unguarded delivery windows."""

# ruff: noqa: F811 -- pytest injects connected from the shared fixture.
import asyncio
from contextlib import closing
import sqlite3
import threading

import pytest

from remote_mng import terminal_journal
from remote_mng.core import Manager
from remote_mng.errors import RemoteError
from test_sessions_v02 import connected  # noqa: F401


TAB = "local-browser-tab"


def snapshot(manager, home):
    home.mkdir()
    with closing(sqlite3.connect(home / "state.sqlite3")) as copy:
        manager.store.db.backup(copy)


async def test_live_keys_have_durable_reservations_and_independent_receipts(connected, tmp_path, monkeypatch):
    manager, terminal, sid, _ = connected
    session = manager.sessions[sid]
    claim = await manager.session_claim(sid, force=True, controller="developer:" + TAB)
    journal = manager.collaboration.typing
    assert journal.prepare(session, "other-browser-tab") is None
    monkeypatch.setattr("remote_mng.terminal_journal._IDLE", 0.05)
    prefix = journal.prepare(session, TAB)
    if not journal.enabled:
        pytest.skip("The host SQLite build does not enable full WAL synchronization")
    rid = prefix + "-00"
    # A snapshot containing only the stable reservation models losing the
    # newest WAL tail on machine power loss. No actual input can be inferred.
    snapshot(manager, tmp_path / "power-off")
    with pytest.raises(RemoteError, match="No direct input"):
        manager.collaboration.input_receipt(sid, rid)

    before = []

    async def inspect_pending(data):
        assert not manager.store.db.in_transaction and not journal.writer.in_transaction
        before.append(manager.collaboration.input_receipt(sid, rid))
        assert manager.session_get(sid)["input_generation"] == 1
        snapshot(manager, tmp_path / "dispatch")

    terminal.on_write = inspect_pending
    args = (sid, claim["control_token"], rid, "字", claim["control_changed_at"])
    sent = await manager.collaboration.direct_input(*args, live=True)
    assert sent["written"] and sent["outcome"] == "input_sent"
    assert before[0]["outcome"] == "unknown"
    assert await manager.collaboration.direct_input(*args) == sent
    with pytest.raises(RemoteError, match="different batch"):
        await manager.collaboration.direct_input(*args[:3], "a", args[-1], live=True)
    assert terminal.writes == ["字"]
    snapshot(manager, tmp_path / "acknowledged")
    assert manager.store.db.execute("PRAGMA synchronous").fetchone()[0] >= 2
    assert manager.collaboration.events(sid, 0)[-1]["request_id"] == rid
    assert "字" not in "\n".join(manager.store.db.iterdump())

    async with asyncio.timeout(2):
        while sid in journal.pending:
            await asyncio.sleep(0.01)
    assert manager.store.db.execute("SELECT first_key FROM terminal_typing_windows").fetchone()[0] == 1
    for name in ("power-off", "dispatch", "acknowledged"):
        restarted = Manager(tmp_path / name)
        try:
            assert restarted.session_get(sid)["state"] == "disconnected"
            found = await restarted.dispatch("session.input.get", {"id": sid, "request_id": rid})
            if name == "power-off":
                assert not found["written"] and found["outcome"] == "unknown"
            else:
                assert found == (sent if name == "acknowledged" else before[0])
            with pytest.raises(RemoteError, match="No direct input"):
                restarted.collaboration.input_receipt(sid, prefix + "-ff")
        finally:
            await restarted.close()


async def test_next_keys_reserved_during_gap_without_widening_uncertainty(connected, tmp_path, monkeypatch):
    manager, terminal, sid, _ = connected
    claim = await manager.session_claim(sid, force=True, controller="developer:" + TAB)
    token, epoch = claim["control_token"], claim["control_changed_at"]
    journal = manager.collaboration.typing
    prefix = journal.prepare(manager.sessions[sid], TAB)
    if not prefix:
        pytest.skip("The host SQLite build does not enable full WAL synchronization")
    monkeypatch.setattr("remote_mng.terminal_journal._IDLE", 90)

    def rid(n):
        return f"{prefix}-{n:02x}"

    sent = await manager.collaboration.direct_input(sid, token, rid(53), "x", epoch, live=True)
    async with asyncio.timeout(2):
        while sid in journal.pending or journal.syncing:
            await asyncio.sleep(0.01)
    snapshot(manager, tmp_path / "moved")
    # No new barrier on the 65th key. If an uninterrupted burst consumes
    # the window, the first uncovered key must reserve before dispatch.
    db = manager.store.db
    before = db.total_changes
    for n in (63, 64, 117):
        assert journal.connection(sid, epoch, rid(n), "a") is journal.writer
    assert db.total_changes == before
    assert journal.connection(sid, epoch, rid(118), "b") is journal.writer
    assert db.total_changes > before
    restarted = Manager(tmp_path / "moved")
    try:
        assert restarted.collaboration.input_receipt(sid, rid(53)) == sent
        for n in (54, 64, 117):
            assert restarted.collaboration.input_receipt(sid, rid(n))["outcome"] == "unknown"
        for n in (52, 118):
            with pytest.raises(RemoteError, match="No direct input"):
                restarted.collaboration.input_receipt(sid, rid(n))
    finally:
        await restarted.close()
    assert terminal.writes == ["x"]


@pytest.mark.parametrize("finish", ["completed", "incomplete", "failed", "replaced", "closed"])
async def test_slow_sync_does_not_freeze_keys_or_give_unconfirmed_ranges_to_a_writer(
    connected, monkeypatch, finish
):
    manager, terminal, sid, _ = connected
    claim = await manager.session_claim(sid, force=True, controller="developer:" + TAB)
    token, epoch = claim["control_token"], claim["control_changed_at"]
    journal = manager.collaboration.typing
    prefix = journal.prepare(manager.sessions[sid], TAB)
    if not prefix or not sqlite3.threadsafety:
        pytest.skip("Host SQLite does not support concurrent WAL readers")
    original = terminal_journal._checkpoint
    started, resume = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    main = threading.get_ident()
    results = []

    def delayed(path):
        assert threading.get_ident() != main
        result = original(path)
        results.append(result)
        loop.call_soon_threadsafe(started.set)
        assert resume.wait(5)
        if finish == "failed":
            raise sqlite3.OperationalError("disk sync failed")
        return 0 if finish == "incomplete" else result

    monkeypatch.setattr(terminal_journal, "_checkpoint", delayed)

    async def send(index, char):
        return await manager.collaboration.direct_input(
            sid, token, f"{prefix}-{index:02x}", char, epoch, live=True
        )

    assert (await send(47, "a"))["written"]
    try:
        async with asyncio.timeout(2):
            await started.wait()
            assert len(results) == 1 and results[0] > 0
            db = manager.store.db
            before = db.total_changes
            for n in range(48, 56):
                assert (await send(n, "b"))["written"]
            assert terminal.writes == ["a"] + ["b"] * 8 and db.total_changes == before
            # The older range is the only one we can rely on at this point.
            assert journal.connection(sid, epoch, prefix + "-02", "x") is db
            if finish == "replaced":
                assert (await send(64, "z"))["written"]
                assert db.total_changes > before
            elif finish == "closed":
                journal.release(sid)
    finally:
        resume.set()
    async with asyncio.timeout(2):
        while journal.syncing:
            await asyncio.sleep(0.01)
    assert not db.in_transaction and not journal.writer.in_transaction
    assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
    row = db.execute("SELECT first_key FROM terminal_typing_windows WHERE session_id=?", (sid,)).fetchone()
    if finish == "closed":
        assert row is None and sid not in journal.windows
    elif finish == "replaced":
        assert row == (64,) and journal.windows[sid][2] == 64
    else:
        assert row == (48,) and journal.windows[sid][2] == 48
        assert (await send(64, "z"))["written"]
    assert terminal.writes.count("z") == int(finish != "closed")
    assert (await send(47, "a"))["written"] and terminal.writes.count("a") == 1
    await manager.close()
    assert not journal.pending and not journal.syncing


@pytest.mark.parametrize("end", ["next", "pause", "idle", "limit", "release", "close", "heartbeat"])
async def test_checkpoint_does_not_restart_the_wal_on_each_typing_burst(connected, monkeypatch, end):
    manager, terminal, sid, _ = connected
    claim = await manager.session_claim(sid, force=True, controller="developer:" + TAB)
    journal = manager.collaboration.typing
    prefix = journal.prepare(manager.sessions[sid], TAB)
    if not prefix or not sqlite3.threadsafety:
        pytest.skip("Host SQLite does not support concurrent WAL readers")
    monkeypatch.setattr(terminal_journal, "_REUSE_SECONDS", 0.2 if end == "idle" else 5)
    if end in ("pause", "heartbeat"):
        monkeypatch.setattr(terminal_journal, "_IDLE", 0.025)
    if end == "limit":
        monkeypatch.setattr(terminal_journal, "_REUSE_FRAMES", 1)

    async def send(index):
        sent = await manager.collaboration.direct_input(
            sid, claim["control_token"], f"{prefix}-{index:02x}", "x", claim["control_changed_at"], live=True
        )
        assert sent["written"]

    with closing(sqlite3.connect(journal.path, timeout=0)) as other:

        def restart():
            return other.execute("PRAGMA wal_checkpoint(RESTART)").fetchone()

        index = 4 if end == "pause" else 31
        if end == "heartbeat":
            await manager.session_heartbeat(sid, claim["control_token"])
        else:
            await send(index)
        async with asyncio.timeout(3):
            while journal.pending or journal.syncing:
                await asyncio.sleep(0.005)
        if end not in ("limit", "heartbeat"):
            # A complete checkpoint, but the next writer can still append.
            busy, frames, copied = restart()
            assert busy and frames == copied and frames > 0
        if end in ("next", "pause"):
            await send(index + 1)
            await asyncio.sleep(0)
            busy, appended, copied = restart()
            assert not busy and appended == copied and appended > frames
        elif end == "idle":
            async with asyncio.timeout(2):
                while restart()[0]:
                    await asyncio.sleep(0.01)
        elif end == "release":
            journal.release(sid)
        elif end == "close":
            await manager.close()
        assert not restart()[0]
        assert other.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert terminal.writes == ["x"] * {"next": 2, "pause": 2, "heartbeat": 0}.get(end, 1)


async def test_typing_boundary_and_original_error_paths(connected, monkeypatch):
    manager, terminal, sid, _ = connected
    claim = await manager.session_claim(sid, force=True, controller="developer:" + TAB)
    token, epoch = claim["control_token"], claim["control_changed_at"]
    journal = manager.collaboration.typing
    prefix = "key-" + "a" * 32
    for rid, data in [
        (prefix + "-01", "\r"),
        (prefix + "-02", "paste"),
        (prefix + "-03", "\x03"),
        (prefix + "-04", "\x1b[A"),
        (prefix + "-40", "a"),
        ("ordinary", "b"),
    ]:
        assert journal.connection(sid, epoch, rid, data) is manager.store.db
    await manager.collaboration.direct_input(sid, token, prefix + "-01", "c", epoch)
    assert not journal.windows

    def unavailable():
        raise sqlite3.OperationalError("no auxiliary connection")

    monkeypatch.setattr(journal, "_connect", unavailable)
    sent = await manager.collaboration.direct_input(sid, token, prefix + "-02", "d", epoch, live=True)
    assert sent["written"] and terminal.writes == ["c", "d"] and not journal.windows
    assert manager.collaboration.input_receipt(sid, sent["request_id"]) == sent


async def test_unfinished_checkpoint_behind_a_real_reader_requires_a_full_commit(connected, monkeypatch):
    manager, terminal, sid, _ = connected
    claim = await manager.session_claim(sid, force=True, controller="developer:" + TAB)
    journal = manager.collaboration.typing
    prefix = journal.prepare(manager.sessions[sid], TAB)
    if not prefix or not sqlite3.threadsafety:
        pytest.skip("Host SQLite does not support concurrent WAL readers")
    checks = []
    original = terminal_journal._checkpoint

    def observe(path):
        result = original(path)
        checks.append(result)
        return result

    monkeypatch.setattr(terminal_journal, "_checkpoint", observe)
    with closing(sqlite3.connect(journal.path)) as reader:
        reader.execute("BEGIN")
        read = "SELECT first_key FROM terminal_typing_windows WHERE session_id=?"
        assert reader.execute(read, (sid,)).fetchone()[0] == 0
        db = manager.store.db
        before = db.total_changes
        result = await manager.collaboration.direct_input(
            sid, claim["control_token"], prefix + "-2f", "a", claim["control_changed_at"], live=True
        )
        assert result["written"] and terminal.writes == ["a"]
        async with asyncio.timeout(3):
            while journal.pending or journal.syncing:
                await asyncio.sleep(0.01)
        assert checks == [0]
        assert db.total_changes > before
        assert db.execute(read, (sid,)).fetchone()[0] == 48
        assert reader.execute(read, (sid,)).fetchone()[0] == 0
    assert db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() == (0, 0, 0)
    assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert manager.collaboration.input_receipt(sid, result["request_id"]) == result


async def test_live_keys_fall_back_before_dispatch_on_auxiliary_transaction_failure(connected, monkeypatch):
    manager, terminal, sid, _ = connected
    claim = await manager.session_claim(sid, force=True, controller="developer:" + TAB)
    journal = manager.collaboration.typing
    prefix = journal.prepare(manager.sessions[sid], TAB)
    if not prefix:
        pytest.skip("The host SQLite build does not enable full WAL synchronization")
    original = manager.store.write_record

    def fail_after_receipt(record, *, db=None):
        if db is journal.writer:
            assert db.in_transaction
            raise sqlite3.OperationalError("auxiliary writer is unavailable")
        return original(record, db=db)

    monkeypatch.setattr(manager.store, "write_record", fail_after_receipt)
    args = (sid, claim["control_token"], prefix + "-00", "y", claim["control_changed_at"])
    receipt = await manager.collaboration.direct_input(*args, live=True)
    assert not journal.enabled and not journal.writer.in_transaction
    assert receipt["written"] and receipt["outcome"] == "input_sent"
    assert await manager.collaboration.direct_input(*args, live=True) == receipt
    assert terminal.writes == ["y"] and manager.session_get(sid)["input_generation"] == 1


async def test_delayed_write_after_idle_sync_commits_its_receipt_in_full(connected, monkeypatch):
    manager, terminal, sid, _ = connected
    claim = await manager.session_claim(sid, force=True, controller="developer:" + TAB)
    journal = manager.collaboration.typing
    prefix = journal.prepare(manager.sessions[sid], TAB)
    if not prefix:
        pytest.skip("The host SQLite build does not enable full WAL synchronization")
    monkeypatch.setattr("remote_mng.terminal_journal._IDLE", 0.02)
    changes = []

    async def slow_transport(data):
        async with asyncio.timeout(2):
            while sid in journal.pending:
                await asyncio.sleep(0.01)
        changes.append(journal.writer.total_changes)

    terminal.on_write = slow_transport
    sent = await manager.collaboration.direct_input(
        sid, claim["control_token"], prefix + "-00", "x", claim["control_changed_at"], live=True
    )
    assert sent["written"] and terminal.writes == ["x"]
    # The receipt was written after the last sync. It must not be left
    # waiting indefinitely for a subsequent key to force it to disk.
    assert changes == [journal.writer.total_changes]


async def test_live_partial_write_is_not_replayed_or_marked_success(connected):
    manager, terminal, sid, _ = connected
    claim = await manager.session_claim(sid, force=True, controller="developer:" + TAB)

    async def partial(data):
        raise OSError("transport interrupted")

    terminal.on_write = partial
    rid = "key-" + "b" * 32 + "-3f"
    args = (sid, claim["control_token"], rid, "y", claim["control_changed_at"])
    receipt = await manager.collaboration.direct_input(*args, live=True)
    assert not receipt["written"] and receipt["outcome"] == "unknown"
    assert await manager.collaboration.direct_input(*args, live=True) == receipt
    assert terminal.writes == ["y"]
    await manager.close()
    assert not manager.collaboration.typing.pending and manager.collaboration.typing.writer is None


@pytest.mark.parametrize("collect", [False, True], ids=["presence", "metrics"])
async def test_scheduled_monitor_does_not_sync_the_typing_thread_for_unchanged_status(
    connected, monkeypatch, collect
):
    from test_monitoring import framed

    manager, _, sid, _ = connected
    service = manager.monitoring
    binding = manager.target_check_binding("board")
    observation = {"boot_id": "same"}
    failed = False

    async def presence(*args):
        if failed:
            raise RemoteError("connection_failed", "test fixture offline")

    async def probe(cfg, command, timeout):
        await presence()
        nonce = command.split("RMG_MON_NONCE=", 1)[1][:32]
        return {"exit_code": 0, "stdout": framed({**observation, "nonce": nonce, "done": nonce})}

    monkeypatch.setattr(service, "_presence", presence)
    monkeypatch.setattr("remote_mng.transports.run_command", probe)
    if not collect:
        monkeypatch.setattr("remote_mng.monitoring.declared_profile", lambda *_: "ibmc-cli")
    await service.refresh("board")
    claim = await manager.session_claim(sid, force=True, controller="developer:" + TAB)
    journal = manager.collaboration.typing
    prefix = journal.prepare(manager.sessions[sid], TAB)
    if not prefix:
        pytest.skip("The host SQLite build does not enable full WAL synchronization")
    monkeypatch.setattr(terminal_journal, "_IDLE", 30)
    await manager.collaboration.direct_input(
        sid, claim["control_token"], prefix + "-00", "a", claim["control_changed_at"], live=True
    )
    timer = journal.pending[sid]
    primary, auxiliary = [], []
    manager.store.db.set_trace_callback(primary.append)
    journal.writer.set_trace_callback(auxiliary.append)

    async def check(shared, *, scheduled=True):
        primary.clear()
        auxiliary.clear()
        result = await service._refresh("board", binding, scheduled)
        assert not manager.store.db.in_transaction and not journal.writer.in_transaction
        assert result["snapshot"]["state"] == ("unreachable" if failed else "online")
        for name in ("device_monitor", "monitor_connections"):
            if name == "monitor_connections" and failed:
                continue
            sql = "INSERT OR REPLACE INTO " + name
            assert any(row.startswith(sql) for row in auxiliary) is shared
            assert any(row.startswith(sql) for row in primary) is not shared

    try:
        await check(True)
        await check(False, scheduled=False)
        service.configure("board", {"enabled": True})
        await check(False)
        service.configure("board", {"enabled": False})
        if collect:
            observation["boot_id"] = "new-boot"
            await check(False)
            assert any(row.startswith("INSERT INTO device_events") for row in primary)
        failed = True
        await check(False)
        failed = False
        await check(False)
        await check(True)
        # A failure between updating the route and its sample must roll back
        # both. Do not reschedule a key, consume a slot, or mutate its receipt.
        previous = service.evidence.all_routes()
        journal.writer.execute("""CREATE TEMP TRIGGER fail_sample BEFORE INSERT ON device_monitor
            BEGIN SELECT RAISE(ABORT,'sample failed'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="sample failed"):
            await service._refresh("board", binding, True)
        assert service.evidence.all_routes() == previous
        assert journal.pending[sid] is timer and not timer.cancelled()
        assert manager.collaboration.input_receipt(sid, prefix + "-00")["written"]
        journal.writer.execute("DROP TRIGGER fail_sample")
        journal.release(sid)
        await check(False)
    finally:
        manager.store.db.set_trace_callback(None)
        journal.writer.set_trace_callback(None)

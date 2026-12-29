"""Updates close real local managers and preserve uncertain execution evidence."""
# ruff: noqa: F811 -- pytest injects the imported fixture.
import asyncio
import json
import os
import sqlite3
import subprocess
import sys

import pytest

from remote_mng import __version__, update_manager, updates
from remote_mng.client import Client
from remote_mng.config import Config, atomic_json
from remote_mng.errors import RemoteError
from remote_mng.process_ownership import signal_process
from remote_mng.runtime import command_prefix, subprocess_environment
from remote_mng.update_ownership import process_stamp
from test_transports import ssh_target  # noqa: F401


@pytest.mark.parametrize("legacy", [True, False])
async def test_update_closes_active_real_manager_and_attributes_sessions(tmp_path, ssh_target, monkeypatch, legacy):
    home = tmp_path / "state's 中文"
    target, _ = ssh_target
    Config(home).put("loopback", target)
    prefix = command_prefix()
    with (tmp_path / "manager.log").open("wb") as log:
        process = subprocess.Popen([*prefix, "--home", str(home), "server", "run"],
                                   stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                   env=subprocess_environment(independent=True),
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        try:
            client = Client(home, autostart=False)
            for _ in range(150):
                if await client.healthy(client.info()):
                    break
                assert process.poll() is None, (tmp_path / "manager.log").read_text(errors="replace")
                await asyncio.sleep(0.05)
            info = client.info()
            opened = await client.request(info, "session.open", {"target": "loopback"})
            record = {"id": "e" * 32, "events": [], "plan": {
                "action": "update", "installation": {"kind": "uv_tool", "cli_command": prefix},
                "current_version": __version__, "target_version": __version__, "install_dir": str(tmp_path / "install")}}
            identity = await asyncio.to_thread(update_manager.capture_manager, home, info, record)
            assert identity["pid"] == info["pid"] and identity["started"] == process_stamp(info["pid"])
            if os.name == "nt":
                original_run = subprocess.run

                def slow_inventory(args, *extra, **options):
                    # Preserve the per-manager command-line verification. An unrelated
                    # system-wide PowerShell query must not gate a verified upgrade.
                    if isinstance(args, list) and "Get-CimInstance Win32_Process |" in str(args[-1]):
                        raise subprocess.TimeoutExpired("process inventory", timeout=10)
                    return original_run(args, *extra, **options)

                monkeypatch.setattr(subprocess, "run", slow_inventory)
            if legacy:
                request = Client.request
                async def old_request(self, info, method, params=None, timeout=90):
                    if method == "server.update.shutdown":
                        raise RemoteError("unknown_method", "Legacy manager")
                    return await request(self, info, method, params, timeout)
                monkeypatch.setattr(Client, "request", old_request)
            updates._directory(home, create=True)
            atomic_json(home / "runtime/update-switch.json", {"id": record["id"]})
            assert await updates._stop_for_update(home, record)
            await asyncio.to_thread(process.wait, timeout=5)
            assert record["shutdown"]["state"] == "completed"
            with sqlite3.connect(home / "state.sqlite3") as db:
                saved = json.loads(db.execute("SELECT data FROM records WHERE id=?", (opened["id"],)).fetchone()[0])
            assert saved["state"] == "closed"
            assert saved["disconnect"]["code"] == "update_shutdown"
            assert saved["disconnect"]["update_id"] == record["id"]
            assert not client.info_path.exists()
        finally:
            if process.poll() is None:
                process.terminate()
            await asyncio.to_thread(process.wait, timeout=10)


def test_process_stop_rejects_changed_creation_identity():
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                               creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    try:
        with pytest.raises(RemoteError, match="changed"):
            signal_process({"pid": process.pid, "started": "different-process"}, force=True)
        assert process.poll() is None
    finally:
        process.terminate()
        process.wait(timeout=10)


def test_legacy_shutdown_marks_sent_work_unknown_and_queued_tests_cancelled(tmp_path):
    home = tmp_path
    with sqlite3.connect(home / "state.sqlite3") as db:
        db.execute("CREATE TABLE records (id TEXT PRIMARY KEY,kind TEXT,data TEXT)")
        db.execute("CREATE TABLE testing_runs (id TEXT PRIMARY KEY,data TEXT)")
        db.execute("CREATE TABLE workflow_runs (id TEXT PRIMARY KEY,state TEXT,updated_at REAL,record TEXT)")
        records = [
            {"id": "session", "kind": "session", "state": "open"},
            {"id": "operation", "kind": "exec", "state": "running"},
            {"id": "background", "kind": "job_reference", "state": "running", "job_id": "original-job"},
        ]
        for value in records:
            db.execute("INSERT INTO records VALUES (?,?,?)", (value["id"], value["kind"], json.dumps(value)))
        for state in ("queued", "running"):
            db.execute("INSERT INTO testing_runs VALUES (?,?)", (state, json.dumps({"id": state, "state": state})))
        flow = {"id": "flow", "state": "running", "steps": [{"id": "sent", "state": "running"}, {"id": "later", "state": "queued"}]}
        db.execute("INSERT INTO workflow_runs VALUES (?,?,?,?)", ("flow", "running", 0, json.dumps(flow)))
    receipt = {"id": "e" * 32, "update_id": "e" * 32, "sessions": []}
    update_manager.finish_shutdown(home, receipt)
    with sqlite3.connect(home / "state.sqlite3") as db:
        records = {id: json.loads(raw) for id, raw in db.execute("SELECT id,data FROM records")}
        tests = {id: json.loads(raw) for id, raw in db.execute("SELECT id,data FROM testing_runs")}
        flow = json.loads(db.execute("SELECT record FROM workflow_runs").fetchone()[0])
    assert records["session"]["state"] == "closed"
    assert records["operation"]["state"] == "unknown"
    assert records["background"]["job_id"] == "original-job"
    assert records["background"]["state"] == "running"
    assert tests["queued"]["state"] == "cancelled"
    assert tests["running"]["state"] == "needs_attention"
    assert tests["running"]["verdict"] == "unknown"
    assert flow["state"] == "unknown" and flow["steps"][1]["state"] == "skipped"
    assert receipt["state"] == "completed"


async def test_legacy_shutdown_captures_child_spawned_during_test_cancellation(tmp_path, monkeypatch):
    """Use an OS process tree; only the legacy RPC transport is simulated."""
    home = tmp_path / "state"
    runtime = home / "runtime"
    runtime.mkdir(parents=True)
    fixture = tmp_path / "fixture"
    package = fixture / "remote_mng"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    trigger, marker, stop = (tmp_path / name for name in ("spawn", "grandchild.pid", "stop"))
    launcher = (
        "import subprocess,sys,time;from pathlib import Path\n"
        f"while not Path({str(trigger)!r}).exists(): time.sleep(.02)\n"
        "child=subprocess.Popen([sys._base_executable,'-c','import time;time.sleep(300)'])\n"
        f"Path({str(marker)!r}).write_text(str(child.pid))\n"
        "time.sleep(300)\n"
    )
    (package / "__main__.py").write_text(
        "import json,os,subprocess,sys,time\nfrom pathlib import Path\nfrom filelock import FileLock\n"
        f"with FileLock({str(runtime / 'daemon.lock')!r}):\n"
        f" child=subprocess.Popen([sys._base_executable,'-c',{launcher!r}])\n"
        f" Path({str(runtime / 'server.json')!r}).write_text(json.dumps(dict(pid=os.getpid(),port=1,token='fixture-only')))\n"
        f" while not Path({str(stop)!r}).exists(): time.sleep(.02)\n"
        " child.terminate();child.wait()\n", encoding="utf-8")
    env = subprocess_environment(independent=True)
    env["PYTHONPATH"] = str(fixture)
    prefix = [sys.executable, "-P", "-m", "remote_mng"]
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    process = subprocess.Popen([*prefix, "--home", str(home), "server", "run"], env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
    unrelated = subprocess.Popen([sys._base_executable, "-c", "import time;time.sleep(300)"], creationflags=flags)
    client = Client(home, autostart=False)
    record = {"id": "d" * 32, "events": [], "plan": {"action": "update", "current_version": __version__,
        "target_version": __version__, "install_dir": str(tmp_path / "install"),
        "installation": {"kind": "uv_tool", "cli_command": prefix}}}
    grandchild = None
    try:
        for _ in range(200):
            if client.info():
                break
            assert process.poll() is None
            await asyncio.sleep(.02)
        info = client.info()
        assert info
        async def request(self, endpoint, method, params=None, timeout=90):
            nonlocal grandchild
            assert endpoint == info
            if method == "server.update.shutdown":
                raise RemoteError("unknown_method", "Legacy fixture")
            if method == "server.status":
                return {"running": True, "update": {"blockers": [
                    {"code": "interactive_tests", "ids": ["test"]}, {"code": "active_workflows", "ids": ["flow"]}]}}
            if method == "test.get":
                return {"id": "test", "target": "fixture"}
            if method == "test.cancel":
                initial = list(record["local_executions"])
                trigger.write_text("spawn")
                for _ in range(200):
                    if marker.exists():
                        break
                    await asyncio.sleep(.02)
                grandchild = {"pid": int(marker.read_text()), "started": process_stamp(int(marker.read_text()))}
                assert grandchild["started"] and grandchild not in initial
            if method == "workflow.stop":
                assert grandchild in record["local_executions"]
            if method == "server.stop":
                stop.write_text("exit")
            return {}
        monkeypatch.setattr(Client, "request", request)
        updates._directory(home, create=True)
        assert await updates._stop_for_update(home, record)
        await asyncio.to_thread(process.wait, 5)
        assert grandchild in record["local_executions"]
        assert not updates._is_running(grandchild["pid"]) or process_stamp(grandchild["pid"]) != grandchild["started"]
        assert unrelated.poll() is None
        assert record["shutdown"]["state"] == "completed"
    finally:
        stop.write_text("exit")
        if grandchild:
            await update_manager.finish_local_executions([grandchild])
        try:
            await asyncio.to_thread(process.wait, 5)
        except subprocess.TimeoutExpired:
            process.terminate()
            await asyncio.to_thread(process.wait, 5)
        unrelated.terminate()
        await asyncio.to_thread(unrelated.wait, 5)


async def test_legacy_shutdown_never_swallows_process_identity_error(tmp_path):
    from unittest.mock import AsyncMock
    client = AsyncMock()
    client.request.return_value = {"update": {"blockers": [{"code": "active_workflows", "ids": ["flow"]}]}}
    refresh = AsyncMock(side_effect=RemoteError("update_manager_identity", "Fixture identity changed"))
    with pytest.raises(RemoteError, match="identity changed"):
        await update_manager.legacy_shutdown(tmp_path, client, {"pid": os.getpid()}, "f" * 32,
                                             refresh_local_executions=refresh)
    assert [call.args[1] for call in client.request.await_args_list] == ["server.status"]


@pytest.mark.skipif(os.name != "nt", reason="Windows retains exited process objects while handles are open")
def test_process_stop_accepts_already_exited_owned_process():
    process = subprocess.Popen([sys._base_executable, "-c", "import time;time.sleep(.2)"],
                               creationflags=subprocess.CREATE_NO_WINDOW)
    identity = {"pid": process.pid, "started": process_stamp(process.pid)}
    assert identity["started"]
    process.wait(timeout=5)
    # Keep Popen's process handle alive: Windows can still open this PID even
    # though it has released all executable files and sockets.
    signal_process(identity, force=True)


@pytest.mark.skipif(os.name != "nt", reason="Windows process-handle race")
@pytest.mark.parametrize("exits_during_signal", [True, False])
def test_failed_terminate_only_accepts_confirmed_exit(monkeypatch, exits_during_signal):
    from remote_mng import process_ownership
    process = subprocess.Popen([sys._base_executable, "-c", "import time;time.sleep(30)"],
                               creationflags=subprocess.CREATE_NO_WINDOW)
    identity = {"pid": process.pid, "started": process_stamp(process.pid)}
    library = process_ownership.ctypes.WinDLL
    kernel = library("kernel32", use_last_error=True)
    def raced_terminate(handle, exit_code):
        if exits_during_signal:
            process.terminate()
            process.wait(timeout=5)
        process_ownership.ctypes.set_last_error(5)
        return 0
    kernel.TerminateProcess = raced_terminate
    monkeypatch.setattr(process_ownership.ctypes, "WinDLL", lambda name, **options:
                        kernel if name == "kernel32" else library(name, **options))
    try:
        if exits_during_signal:
            signal_process(identity, force=True)
        else:
            with pytest.raises(RemoteError, match="did not terminate"):
                signal_process(identity, force=True)
            assert process.poll() is None
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=5)


def test_shutdown_database_connections_close_before_file_replacement(tmp_path, monkeypatch):
    from contextlib import closing
    database = tmp_path / "state.sqlite3"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("CREATE TABLE records (id TEXT PRIMARY KEY,kind TEXT,data TEXT)")
        value = {"id": "session", "kind": "session", "state": "open"}
        db.execute("INSERT INTO records VALUES (?,?,?)", ("session", "session", json.dumps(value)))
    connections = []
    connect = sqlite3.connect
    class ObservedConnection(sqlite3.Connection):
        closed = False
        def close(self):
            self.closed = True
            return super().close()
    def tracked(*args, **kwargs):
        connection = connect(*args, **kwargs, factory=ObservedConnection)
        connections.append(connection)
        return connection
    monkeypatch.setattr(update_manager.sqlite3, "connect", tracked)
    try:
        assert update_manager._session_snapshot(tmp_path)[0]["id"] == "session"
        update_manager.finish_shutdown(tmp_path, {"id": "e" * 32, "update_id": "e" * 32, "sessions": []})
        assert len(connections) == 2 and all(connection.closed for connection in connections)
        moved = database.with_name("closed.sqlite3")
        database.rename(moved)
        moved.unlink()
        assert not moved.exists()
    finally:
        for connection in connections:
            connection.close()


@pytest.mark.skipif(os.name != "nt" or sys.executable == sys._base_executable,
                    reason="Windows venv redirector lifecycle")
async def test_local_cleanup_waits_for_real_venv_process_tree_exit():
    unrelated = subprocess.Popen([sys._base_executable, "-c", "import time;time.sleep(120)"],
                                 creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        for _ in range(5):
            program = "import os,time;print(os.getpid(),flush=True);time.sleep(120)"
            process = subprocess.Popen([sys.executable, "-c", program], stdout=subprocess.PIPE,
                                       creationflags=subprocess.CREATE_NO_WINDOW)
            identity = {"pid": process.pid, "started": process_stamp(process.pid)}
            try:
                # The native snapshot may finish before the venv starts its interpreter.
                # Wait for the exact child under test, not an arbitrary scheduling delay.
                child_pid = int(await asyncio.wait_for(asyncio.to_thread(process.stdout.readline), timeout=10))
                children = await asyncio.to_thread(update_manager._child_processes, identity)
                assert {"pid": child_pid, "started": process_stamp(child_pid)} in children
                # The redirector owns a kill-on-close Job. Ending it can leave
                # the base interpreter in asynchronous termination while its
                # already captured creation identity still matches.
                await asyncio.to_thread(signal_process, identity, force=True)
                await update_manager.finish_local_executions([identity, *children])
                await asyncio.to_thread(process.wait, 5)
                assert unrelated.poll() is None
            finally:
                if process.poll() is None:
                    process.terminate()
                await asyncio.to_thread(process.wait, 5)
                process.stdout.close()
    finally:
        unrelated.terminate()
        await asyncio.to_thread(unrelated.wait, 5)


@pytest.mark.parametrize("mode", ["grow", "failed", "misaligned", "empty", "always_full"])
def test_windows_manager_inventory_never_uses_a_partial_snapshot(monkeypatch, mode):
    import ctypes
    from ctypes import wintypes
    from types import SimpleNamespace
    from remote_mng import process_ownership

    sizes = []

    def snapshot(buffer, size, written):
        sizes.append(size)
        assert len(sizes) < 16
        result = ctypes.cast(written, ctypes.POINTER(wintypes.DWORD))
        if mode == "failed":
            return 0
        if mode == "misaligned":
            result[0] = 3
        elif mode == "empty":
            result[0] = 0
        elif mode == "always_full" or len(sizes) == 1:
            result[0] = size
        else:
            buffer[0], buffer[1] = 10, 20
            result[0] = 2 * ctypes.sizeof(wintypes.DWORD)
        return 1

    monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_kw: SimpleNamespace(K32EnumProcesses=snapshot),
                        raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    if mode == "grow":
        assert process_ownership._windows_process_ids() == [10, 20]
        assert len(sizes) == 2 and sizes[1] > sizes[0]
    else:
        with pytest.raises(RemoteError) as failure:
            process_ownership._windows_process_ids()
        assert failure.value.code == "update_manager_identity"
        assert failure.value.details["stage"] == "local_executions"

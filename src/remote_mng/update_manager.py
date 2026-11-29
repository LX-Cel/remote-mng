"""Bounded shutdown of the exact local manager selected by an update."""
from __future__ import annotations

import asyncio
import ctypes
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time

from filelock import FileLock, Timeout

from .config import atomic_json
from .errors import RemoteError
from .runtime import external_environment, wait_process_exit
from .store import open_readonly_database
from .update_ownership import process_stamp
from .process_ownership import capture_descendants as _child_processes, process_identity, signal_process as _signal_manager


def _same_path(first, second):
    return os.path.normcase(str(Path(first).resolve())) == os.path.normcase(str(Path(second).resolve()))


def _windows_arguments(command):
    from ctypes import wintypes
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    shell.CommandLineToArgvW.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int))
    shell.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = (wintypes.HLOCAL,)
    count = ctypes.c_int()
    arguments = shell.CommandLineToArgvW(command, ctypes.byref(count))
    if not arguments:
        raise OSError("Could not inspect manager arguments")
    try:
        return [arguments[index] for index in range(count.value)]
    finally:
        kernel.LocalFree(arguments)


def _process_details(pid):
    if os.name == "nt":
        # PID is validated as an integer before this fixed local query. No user
        # command text or path is interpolated into a shell expression.
        command = ("[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false); "
                   f"Get-CimInstance Win32_Process -Filter 'ProcessId = {pid}' | "
                   "Select-Object ExecutablePath,CommandLine | ConvertTo-Json -Compress")
        powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", command],
                                capture_output=True, check=True, timeout=10,
                                env=external_environment(), creationflags=subprocess.CREATE_NO_WINDOW)
        data = json.loads(result.stdout.decode("utf-8-sig"))
        return data["ExecutablePath"], _windows_arguments(data["CommandLine"])
    proc = Path(f"/proc/{pid}")
    return str((proc / "exe").resolve(strict=True)), [os.fsdecode(value) for value in
        (proc / "cmdline").read_bytes().split(b"\0") if value]


def _manager_locked(home):
    try:
        with FileLock(str(home / "runtime/daemon.lock"), timeout=0):
            return False
    except Timeout:
        return True


def capture_manager(home, info, record):
    """Bind shutdown to executable, arguments, state directory and process age."""
    pid = info.get("pid")
    if type(pid) is not int or pid <= 0 or pid == os.getpid():
        raise RemoteError("update_manager_identity", "The selected manager process could not be verified")
    stamp = process_stamp(pid)
    try:
        executable, arguments = _process_details(pid)
        home_index = arguments.index("--home")
        if (not stamp or arguments[-2:] != ["server", "run"]
                or not _same_path(arguments[home_index + 1], home) or not _manager_locked(home)):
            raise ValueError("Manager context differs")
        plan = record["plan"]
        installation = plan["installation"]
        if installation["kind"] == "standalone":
            root = Path(plan["install_dir"])
            allowed = [root / "versions" / version / ("rmg.exe" if os.name == "nt" else "rmg")
                       for version in {plan["current_version"], plan["target_version"]}]
            if not any(_same_path(executable, path) and _same_path(arguments[0], path) for path in allowed):
                raise ValueError("Manager executable differs")
        else:
            command = installation.get("cli_command") or record.get("source_prepared", {}).get("cli_command")
            if (not command or len(command) != 4 or command[1:] != ["-P", "-m", "remote_mng"]
                    or arguments[1:4] != command[1:]):
                raise ValueError("Manager interpreter differs")
            if not _same_path(arguments[0], command[0]):
                # Windows venv redirectors start the base interpreter as a
                # child. Verify that exact live launcher and identical suffix.
                owner = process_identity(pid) if os.name == "nt" else None
                if not owner:
                    raise ValueError("Manager interpreter differs")
                _, parent_args = _process_details(owner["parent"])
                if not _same_path(parent_args[0], command[0]) or parent_args[1:] != arguments[1:]:
                    raise ValueError("Manager launcher differs")
        if process_stamp(pid) != stamp:
            raise ValueError("Manager changed during inspection")
    except (OSError, ValueError, TypeError, KeyError, IndexError, subprocess.SubprocessError):
        raise RemoteError("update_manager_identity", "The selected manager executable and state directory could not be verified",
                          {"pid": pid}) from None
    return {"pid": pid, "started": stamp, "executable": executable, "home": str(home)}


async def terminate_manager(home, client, info, record, identity):
    if await wait_process_exit(identity["pid"], timeout=0.1):
        return
    current = await asyncio.to_thread(capture_manager, home, info, record)
    if current != identity or client.info() != info:
        raise RemoteError("update_manager_identity", "The manager changed before update shutdown")
    children = await asyncio.to_thread(_child_processes, identity)
    await asyncio.to_thread(_signal_manager, identity)
    if not await wait_process_exit(identity["pid"], timeout=8):
        await asyncio.to_thread(_signal_manager, identity, force=True)
        if not await wait_process_exit(identity["pid"], timeout=5):
            raise RemoteError("update_stop_timeout", "The selected manager has not exited")
    await finish_local_executions(children)


async def finish_local_executions(children):
    for child in reversed(children):
        if process_stamp(child["pid"]) != child["started"]:
            continue
        await asyncio.to_thread(_signal_manager, child, force=True)
        if not await wait_process_exit(child["pid"], timeout=5):
            raise RemoteError("update_stop_timeout", "A local execution owned by this manager has not exited")


def receipt_path(home, update_id):
    return home / "updates" / f"shutdown-{update_id}.json"


def save_shutdown(home, receipt):
    path = receipt_path(home, receipt["update_id"])
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    receipt["updated_at"] = time.time()
    atomic_json(path, receipt)


def _session_snapshot(home):
    path = home / "state.sqlite3"
    if not path.exists():
        return []
    with open_readonly_database(path) as db:
        rows = db.execute("SELECT data FROM records WHERE kind='session' AND json_extract(data,'$.state') IN ('open','opening','closing','pending','running','close_failed')")
        return [{key: value.get(key) for key in ("id", "target", "state")}
                for (raw,) in rows if (value := json.loads(raw))]


async def legacy_shutdown(home, client, info, update_id, *, refresh_local_executions=None):
    """Use older public cancellation/exit APIs once, then request manager exit."""
    receipt = {"id": update_id, "update_id": update_id, "state": "closing", "mode": "legacy",
               "manager_pid": info["pid"], "manager_started": process_stamp(info["pid"]),
               "started_at": time.time(), "sessions": await asyncio.to_thread(_session_snapshot, home), "actions": []}
    path = receipt_path(home, update_id)
    if path.exists():
        saved = json.loads(path.read_text(encoding="utf-8"))
        if saved.get("manager_pid") == receipt["manager_pid"] and saved.get("manager_started") == receipt["manager_started"]:
            receipt = saved
    save_shutdown(home, receipt)

    async def refresh():
        if refresh_local_executions is not None:
            await refresh_local_executions()

    async def attempt(method, params):
        entry = {"method": method, "id": params.get("id", params.get("run_id", params.get("target"))), "state": "requested"}
        if method != "server.stop" and any(previous["method"] == method and previous.get("id") == entry["id"]
                                           for previous in receipt["actions"]):
            return None
        receipt["actions"].append(entry)
        save_shutdown(home, receipt)
        try:
            result = await client.request(info, method, params, timeout=2)
            entry["state"] = "acknowledged"
            return result
        except RemoteError as exc:
            entry.update(state="unknown" if exc.code == "daemon_unreachable" else "unavailable", code=exc.code)
        finally:
            save_shutdown(home, receipt)

    async def graceful():
        status = await client.request(info, "server.status", timeout=2)
        blockers = status.get("update", {}).get("blockers", [])
        test_ids = [id for item in blockers if item.get("code") == "interactive_tests" for id in item.get("ids", [])]
        targets = set()
        for test_id in test_ids:
            run = await client.request(info, "test.get", {"id": test_id}, timeout=2)
            if run.get("target") and run["target"] not in targets:
                targets.add(run["target"])
                await attempt("test.pause", {"target": run["target"]})
            request_id = hashlib.sha256(f"{update_id}/cancel/{test_id}".encode()).hexdigest()[:32]
            await refresh()
            await attempt("test.cancel", {"id": test_id, "request_id": request_id})
            await refresh()
        for item in blockers:
            if item.get("code") == "active_workflows":
                for run_id in item.get("ids", []):
                    await refresh()
                    await attempt("workflow.stop", {"run_id": run_id})
        for session in receipt["sessions"]:
            claimed = await attempt("session.claim", {"id": session["id"], "force": True})
            if not claimed:
                continue
            params = {"id": session["id"], "control_token": claimed["control_token"]}
            if claimed.get("profile", {}).get("exit"):
                await attempt("session.leave", params)
            elif claimed.get("shell", {}).get("state") == "ready":
                await attempt("session.write", {**params, "data": "\x03", "newline": False})
            await attempt("session.close", params)

    try:
        async with asyncio.timeout(12):
            await graceful()
    except RemoteError as exc:
        if exc.code == "update_manager_identity":
            raise
        receipt["graceful_outcome"] = "incomplete"
    except TimeoutError:
        receipt["graceful_outcome"] = "incomplete"
    await refresh()
    await attempt("server.stop", {})
    return receipt


def finish_shutdown(home, receipt):
    """Attribute closed sessions after the owning process has released the DB."""
    now = time.time()
    ids = {item["id"] for item in receipt.get("sessions", [])}
    path = home / "state.sqlite3"
    if path.exists():
        with closing(sqlite3.connect(path, timeout=10)) as db, db:
            for id, raw in db.execute("SELECT id,data FROM records WHERE kind='session'").fetchall():
                record = json.loads(raw)
                if id not in ids and record.get("state") not in {"open", "opening", "closing", "pending", "running", "close_failed"}:
                    continue
                record.update(state="closed", status="closed", controller=None, control_state="unavailable",
                              control_expires_at=None, reason="update_shutdown", finished_at=now, updated_at=now,
                              disconnect={"code": "update_shutdown", "message": "Session ended for a version update",
                                          "at": now, "update_id": receipt["update_id"]})
                db.execute("UPDATE records SET data=? WHERE id=?", (json.dumps(record, ensure_ascii=False), id))
                if id not in ids:
                    receipt.setdefault("sessions", []).append({"id": id, "target": record.get("target")})
            for session in receipt.get("sessions", []):
                session.update(state="closed", reason="update_shutdown")
            _finish_interrupted_work(db, receipt, now)
    receipt.update(state="completed", finished_at=now)
    save_shutdown(home, receipt)
    return receipt


def _finish_interrupted_work(db, receipt, now):
    update_id = receipt["update_id"]
    for id, raw in db.execute("""SELECT id,data FROM records WHERE kind IN ('exec','transfer','session_exec','session_step')
            AND json_extract(data,'$.state') IN ('pending','running')""").fetchall():
        record = json.loads(raw)
        record.update(state="unknown", status="unknown", reason="update_shutdown", update_id=update_id, updated_at=now)
        db.execute("UPDATE records SET data=? WHERE id=?", (json.dumps(record, ensure_ascii=False), id))
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "testing_runs" in tables:
        ids = {item["id"] for item in receipt.get("actions", []) if item["method"] == "test.cancel"}
        for id, raw in db.execute("SELECT id,data FROM testing_runs").fetchall():
            run = json.loads(raw)
            if run["state"] not in {"queued", "running"} and not (
                    id in ids and run.get("reason") in {"local_manager_stopped", "local_manager_restarted"}):
                continue
            queued = run["state"] == "queued"
            run.update(state="cancelled" if queued else "needs_attention", reason="update_shutdown",
                       update_id=update_id, verdict="not_evaluated" if queued else "unknown", updated_at=now)
            if queued:
                run.update(finished_at=now, resource_held=False)
            db.execute("UPDATE testing_runs SET data=? WHERE id=?", (json.dumps(run, ensure_ascii=False), id))
            if "testing_history_dirty" in tables:
                db.execute("INSERT OR IGNORE INTO testing_history_dirty VALUES (?)", (id,))
    if "workflow_runs" in tables:
        ids = {item["id"] for item in receipt.get("actions", []) if item["method"] == "workflow.stop"}
        for id, raw in db.execute("SELECT id,record FROM workflow_runs").fetchall():
            run = json.loads(raw)
            if run["state"] not in {"running", "waiting"} and not (
                    id in ids and run.get("reason") == "manager_interrupted"):
                continue
            for step in run["steps"]:
                if step["state"] == "running":
                    step.update(state="unknown", reason="update_shutdown")
                elif step["state"] in {"queued", "waiting"}:
                    step.update(state="skipped", reason="update_shutdown")
            state = "unknown" if any(step["state"] == "unknown" for step in run["steps"]) else "stopped"
            run.update(state=state, reason="update_shutdown", update_id=update_id, updated_at=now)
            db.execute("UPDATE workflow_runs SET state=?,updated_at=?,record=? WHERE id=?",
                       (state, now, json.dumps(run, ensure_ascii=False), id))

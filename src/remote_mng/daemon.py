"""Per-user authenticated daemon owning live sessions; durable jobs live remotely."""
import asyncio
import hmac
import json
import logging
import os
import secrets
import signal
import time

from aiohttp import web
from filelock import FileLock, Timeout

from . import __version__
from .identity import DISTRIBUTION_STAMP
from .browser_site import start_browser_site
from .client import runtime_dir
from .config import atomic_json, home_path
from .core import Manager
from .errors import RemoteError
from .runtime import ensure_windows_username
from .session_identity import caller_scope, session_source


async def run(home=None):
    home = home_path(home)
    runtime = runtime_dir(home)
    switch = runtime / "update-switch.json"
    if switch.exists():
        try:
            update_id = json.loads(switch.read_text(encoding="utf-8"))["id"]
        except (OSError, ValueError, KeyError):
            raise RemoteError("update_in_progress", "Update recovery must inspect the pending switch before starting a daemon") from None
        if os.environ.get("RMG_UPDATE_ID") != update_id:
            raise RemoteError("update_in_progress", "An update owns daemon startup; inspect rmg update status")
    lock = FileLock(str(runtime / "daemon.lock"))
    try:
        lock.acquire(timeout=0)
    except Timeout as exc:
        raise RemoteError("daemon_already_running", "A manager already owns this home directory") from exc
    manager = None
    runner = None
    web_console = None
    token = secrets.token_urlsafe(48)
    ui_token = secrets.token_urlsafe(48)
    stop = asyncio.Event()
    started = time.time()
    info_path = runtime / "server.json"
    try:
        ensure_windows_username()
        manager = Manager(home)
        # The updater verifies the new daemon before accepting business work.
        if switch.exists() and os.environ.get("RMG_UPDATE_ID"):
            manager.maintenance = True

        def overview_status():
            return {"running": True, "pid": os.getpid(), "version": __version__, "started_at": started,
                    **({"distribution_stamp": DISTRIBUTION_STAMP} if DISTRIBUTION_STAMP else {})}

        def server_status():
            from .extensions import revision
            stamp = revision(home)
            return {**({"extension_revision": stamp} if stamp else {}), **overview_status(), "protocol_version": 2, "home": str(home),
                    "sessions": len(manager.sessions), "update": manager.update_readiness(),
                    "editor": {"protocol": 1, "pairing": True, "pinned_transfer": True, "batch_preview": True,
                               "file_inspect": True, "pinned_jobs": True, "workflow_changes": True,
                               "target_identity": True, "reviewed_bindings": True}}

        async def wait_for_observation(request, method, params):
            # Only the disconnected caller's read task is cancelled. Commands,
            # transfers and the manager's late-exit reader keep their own lives.
            task = asyncio.create_task(manager.dispatch(method, params))
            try:
                while not task.done():
                    transport = request.transport
                    if stop.is_set() or transport is None or transport.is_closing():
                        raise asyncio.CancelledError
                    await asyncio.wait({task}, timeout=0.25)
                return task.result()
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

        async def rpc(request):
            supplied = request.headers.get("Authorization", "")
            if request.headers.get("Origin") or not hmac.compare_digest(supplied, "Bearer " + token):
                raise web.HTTPForbidden()
            try:
                payload = await request.json()
                if not isinstance(payload, dict) or not isinstance(payload.get("method"), str):
                    raise RemoteError("invalid_request", "Expected method and params")
                method, params = payload["method"], payload.get("params")
                if method == "server.ping":
                    result = overview_status()
                elif method == "server.status":
                    result = server_status()
                elif method == "server.ui":
                    result = {"url": f"http://127.0.0.1:{port}/ui/#token={ui_token}",
                              "scope": "personal_local_console", "advice": "The URL contains a local access key; do not share it."}
                elif method in {"server.ui.web.prepare", "server.ui.web.open"}:
                    if manager.maintenance:
                        raise RemoteError("update_in_progress", "管理器正在更新，请稍后重新打开控制台。")
                    if method == "server.ui.web.prepare" and (params is None or params == {}):
                        result = await web_console.prepare()
                    elif method == "server.ui.web.open" and isinstance(params, dict) and set(params) == {"port", "origin"}:
                        result = web_console.open(params["port"], params["origin"])
                    else:
                        raise RemoteError("invalid_params", "Web IDE 控制台参数无效。")
                elif method == "server.stop":
                    if manager.update_shutdown:
                        return web.json_response({"ok": True, "result": manager.update_shutdown.snapshot()})
                    blockers = manager.testing.update_blockers()
                    if blockers:
                        raise RemoteError("test_tasks_active", "Resolve or cancel interactive test work before stopping its observer",
                                          {"blockers": blockers, "advice": "Inspect test tasks; stopping observation does not stop a device test"})
                    asyncio.get_running_loop().call_later(0.1, stop.set)
                    result = {"stopping": True, "durable_jobs": "continue_remotely"}
                elif method == "server.update.prepare":
                    result = manager.prepare_update()
                elif method == "server.update.shutdown":
                    if not isinstance(params, dict) or set(params) != {"update_id"}:
                        raise RemoteError("invalid_params", "An update_id is required for manager shutdown")
                    result = manager.shutdown_for_update(params["update_id"], stop.set)
                elif method == "server.update.cancel":
                    if manager.update_shutdown:
                        raise RemoteError("update_in_progress", "The manager is already ending current work",
                                          {"update_id": manager.update_shutdown.id})
                    manager.maintenance = False
                    manager.workflows.resume_file_selections()
                    result = {"maintenance": False}
                elif method == "server.update.stop":
                    if not manager.maintenance:
                        raise RemoteError("update_not_prepared", "Reserve the idle manager before stopping it for an update")
                    result = manager.prepare_update()
                    asyncio.get_running_loop().call_later(0.1, stop.set)
                else:
                    caller = session_source(payload["caller"]) if "caller" in payload else None
                    with caller_scope(caller):
                        if (method in {"session.shared.wait-return", "operation.wait"}
                                or (method in {"session.shared.get", "session.observe", "workbench.report"}
                                    and isinstance(params, dict) and params.get("wait"))):
                            result = await wait_for_observation(request, method, params)
                        else:
                            result = await manager.dispatch(method, params)
                return web.json_response({"ok": True, "result": result})
            except RemoteError as exc:
                return web.json_response({"ok": False, "error": exc.as_dict()})
            except (json.JSONDecodeError, ValueError, KeyError):
                return web.json_response({"ok": False, "error": {"code": "invalid_request", "message": "Invalid request values", "details": {}}})
            except Exception:
                # Do not log exception messages which might contain user secrets.
                logging.error("RPC failed with an internal error", exc_info=False)
                return web.json_response({"ok": False, "error": {"code": "internal_error", "message": "Unexpected internal error", "details": {}}})

        app = web.Application(client_max_size=2 * 1024 * 1024)
        app.router.add_post("/rpc", rpc)
        from .dashboard import install_dashboard
        from .web_console import WebConsole
        install_dashboard(app, manager, ui_token, overview_status, editor_token=token)
        web_console = WebConsole(manager, overview_status)
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=5)
        await runner.setup()
        await start_browser_site(runner)
        manager.monitoring.start()
        manager.workflows.resume_file_selections()
        port = runner.addresses[0][1]
        atomic_json(info_path, {"port": port, "token": token, "pid": os.getpid(), "version": __version__,
                                **({"distribution_stamp": DISTRIBUTION_STAMP} if DISTRIBUTION_STAMP else {})})
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except (NotImplementedError, RuntimeError):
                pass
        await stop.wait()
    finally:
        if runner:
            await runner.cleanup()
        if web_console:
            await web_console.close()
        if manager:
            await manager.close()
        try:
            if info_path.exists() and json.loads(info_path.read_text())["token"] == token:
                info_path.unlink()
        except (OSError, ValueError, KeyError):
            pass
        lock.release()

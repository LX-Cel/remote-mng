"""Local console adapter. Agent launches are unavailable through Web IDE and imported tasks."""
import re

from .agent_profiles import require
from .agent_runtime import PREVIEW_PARAMS, PROFILE_PARAMS, RUN_PARAMS, agent_runtime
from .console_http import console_result, read_console_object


def install_agent_console(app, manager):
    service = agent_runtime(manager)

    async def config(request):
        if request.method in ("GET", "HEAD"):
            return console_result(await service.config("list", {}))
        action = request.match_info["action"]
        params = await read_console_object(request, PROFILE_PARAMS[action], limit=16384)
        return console_result(await service.config(action, params))

    async def preview(request):
        params = await read_console_object(request, PREVIEW_PARAMS, limit=65536)
        return console_result(await service.preview(params))

    async def index(request):
        if request.method in ("GET", "HEAD"):
            return console_result(service.listing())
        lookup = request.path.endswith("/lookup")
        params = await read_console_object(request, {"request_id"} if lookup else {
            "request_id", "preview_id", "confirmed"})
        return console_result(service.start(params, lookup=lookup))

    async def detail(request):
        run_id = request.match_info["id"]
        if request.method in ("GET", "HEAD"):
            cursor = request.query.get("after", "0")
            require(re.fullmatch(r"[0-9]{1,9}", cursor))
            return console_result(service.get(run_id).view(int(cursor)))
        action = request.match_info["action"]
        params = await read_console_object(request, {"owner"} | RUN_PARAMS[action])
        return console_result(await service.act(run_id, action, params))

    async def cleanup(_):
        await service.close()

    app.on_shutdown.append(cleanup)
    root = "/ui/api/"
    app.router.add_get(root + "agent-cli", config)
    app.router.add_post(root + "agent-cli/{action:inspect|probe|save|default|remove}", config)
    app.router.add_post(root + "agent-runs/preview", preview)
    app.router.add_post(root + "agent-runs/lookup", index)
    app.router.add_get(root + "agent-runs", index)
    app.router.add_post(root + "agent-runs", index)
    app.router.add_get(root + "agent-runs/{id}", detail)
    app.router.add_post(root + "agent-runs/{id}/{action:cancel|resize|send|input|finish}", detail)

"""Targeted viewer launches. Browser credentials stay out of Agent receipts."""

import asyncio
from urllib.parse import urlencode, urlsplit
import webbrowser

from .console_http import console_name
from .errors import RemoteError


async def resolve_destination(client, *, session_id=None, target=None):
    if (target is None) == (session_id is None):
        raise RemoteError("invalid_arguments", "请指定一个终端编号或一个设备别名。")
    if session_id is not None:
        console_name(session_id, task=True)
        record = await client.call("session.get", {"id": session_id})
        destination = {"session": session_id, "device": record["target"]}
    else:
        console_name(target)
        record = await client.call("target.environment", {"target": target})
        destination = {"device": target, "generation": record["target_generation"],
                       "fingerprint": record["target_config_fingerprint"]}
    # An older dashboard would ignore the destination and could auto-select
    # another terminal. Check for the matching console capability first.
    try:
        await client.call("session.viewed", {})
    except RemoteError as exc:
        if exc.code != "unknown_method":
            raise
        raise RemoteError("unsupported", "当前管理器不支持定位。请手动在控制台选择，勿中断活动会话。") from exc
    return destination


def with_destination(result, destination):
    # Keep device names, ids and binding information out of HTTP request logs.
    url = urlsplit(result["url"])
    fragment = url.fragment + "&" + urlencode(destination)
    return {**result, "url": url._replace(fragment=fragment).geturl(), "destination": destination}


def open_destination(result, *, local=True):
    dest = result["destination"]
    receipt = {"target": dest["device"], "manager_status": "ready"}
    if "session" in dest:
        receipt["session_id"] = dest["session"]
    opened = False
    if local:
        try:
            opened = bool(webbrowser.open(result["url"]))
        except Exception:
            # OS launchers may include the private URL in an exception.
            pass
    receipt.update(browser_opened=opened, browser_status="requested" if opened else "unavailable")
    if not opened:
        command = "--session " + dest["session"] if "session" in dest else "--device " + dest["device"]
        mode = "--no-open" if local else "--web-ide"
        receipt["advice"] = f"请在同一环境的私人终端运行 rmg ui {command} {mode}，将地址仅用于自己的浏览器。"
    return receipt


async def show_terminal(client, *, session_id=None, target=None):
    from .web_ide import configured_proxy_uri
    destination = await resolve_destination(client, session_id=session_id, target=target)
    result = with_destination(await client.call("server.ui", {}), destination)
    return await asyncio.to_thread(open_destination, result, local=not configured_proxy_uri())

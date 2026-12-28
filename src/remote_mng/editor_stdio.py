"""Private, newline-delimited pipe between a workspace extension and its manager."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import threading

import aiohttp

from .client import Client
from .console_http import console_name
from .editor_channel import PROTOCOL
from .errors import RemoteError


async def serve(home, session, window, environment):
    if not re.fullmatch("[0-9a-f]{16}", window):
        raise RemoteError("invalid_params", "A random per-window identifier is required")
    sid = console_name(session, task=True)
    info = await Client(home, autostart=False).ensure()
    headers = {"Authorization": "Bearer " + info["token"], "X-Editor-Window": window,
               "X-Editor-Environment": environment}
    url = f"http://127.0.0.1:{int(info['port'])}/editor/v1/{sid}"
    try:
        async with aiohttp.ClientSession(trust_env=False) as client:
            async with client.ws_connect(url, protocols=(PROTOCOL,), headers=headers, heartbeat=15,
                                         max_msg_size=4 * 1024 * 1024) as ws:
                if ws.protocol != PROTOCOL:
                    raise RemoteError("editor_unavailable", "当前管理器不支持编辑器通道。")
                await relay(ws)
    except (aiohttp.ClientError, OSError, TimeoutError):
        raise RemoteError("editor_unavailable", "管理器或原终端已断开，请核对最后一条输入。") from None


async def relay(ws):
    loop = asyncio.get_running_loop()
    incoming = asyncio.Queue(maxsize=8)
    fd = sys.stdin.fileno()

    def read_pipe():
        # A pipe on Windows cannot use loop.add_reader(). Avoid tying up an
        # executor on read after loss of the daemon or cancellation of the pipe.
        try:
            while True:
                chunk = os.read(fd, 32768)
                if loop.is_closed():
                    return
                asyncio.run_coroutine_threadsafe(incoming.put(chunk), loop).result()
                if not chunk:
                    return
        except (OSError, RuntimeError):
            if not loop.is_closed():
                loop.call_soon_threadsafe(incoming.put_nowait, b"")

    async def to_manager():
        buf = bytearray()
        while chunk := await incoming.get():
            buf.extend(chunk)
            while (end := buf.find(b"\n")) >= 0:
                if end > 262144:
                    return
                try:
                    await ws.send_str(buf[:end].decode("utf-8"))
                except UnicodeError:
                    return
                del buf[:end + 1]
            if len(buf) > 262144:
                return

    async def to_editor():
        print(json.dumps({"ready": 1}), flush=True)
        async for frame in ws:
            if frame.type != aiohttp.WSMsgType.TEXT:
                break
            print(frame.data, flush=True)

    threading.Thread(target=read_pipe, daemon=True).start()
    tasks = {asyncio.create_task(action()) for action in (to_manager, to_editor)}
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

"""Guide a browser IDE user through its private port-forwarding UI."""

from __future__ import annotations

import os
from urllib.parse import urlsplit

from .errors import RemoteError


_PORT = "{{port}}"


def configured_proxy_uri():
    return (os.environ.get("RMG_WEB_IDE_PROXY_URI") or os.environ.get("VSCODE_PROXY_URI") or "").strip()


def _proxy_template(requested):
    template = configured_proxy_uri()
    if template:
        return template
    # Codespaces variables are present in desktop remote sessions too. Only
    # select this adapter after the user deliberately chooses browser IDE mode.
    if requested and os.environ.get("CODESPACES") == "true":
        name = os.environ.get("CODESPACE_NAME")
        domain = os.environ.get("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN")
        if name and domain:
            return f"https://{name}-{_PORT}.{domain}"
    if requested:
        raise RemoteError(
            "web_ide_proxy_unavailable",
            "未找到此 IDE 的私有转发地址。请让管理员配置 RMG_WEB_IDE_PROXY_URI。",
        )
    return None


def _show_guide(port, expected):
    print(
        f"控制台已在远程工作区启动。将端口 {port} 转发后即可从浏览器访问。\n\n"
        "1. 打开 VS Code 底部的「端口 / Ports」面板。\n"
        "   找不到时，在命令面板搜索「Ports: Focus on Ports View」。\n"
        f"2. 找到 {port} 这一行。如果还没有，点「添加端口」，输入 {port} 并回车。\n"
        "   确认可见性为「私有」。没有此选项时，确认转发地址受 IDE 登录保护。\n"
        f"3. 在 {port} 这一行，点击 HTTPS 转发地址旁的复制按钮。\n"
        f"   转发地址应为 {expected}\n\n"
        "粘贴该地址并回车，工具会生成完整的控制台链接。直接回车可取消。",
        flush=True,
    )


def _local_address(value):
    try:
        host = urlsplit(value if "://" in value else "//" + value).hostname
    except ValueError:
        return False
    return host == "localhost" or host == "::1" or bool(host and host.startswith("127."))


async def maybe_open_web_ide(client, *, requested, interactive):
    if not interactive:
        if requested:
            raise RemoteError("invalid_arguments", "Web IDE 引导需要交互终端。请在终端执行 rmg ui --web-ide。")
        return None
    template = _proxy_template(requested)
    if template is None:
        return None

    from .web_console import canonical_web_origin

    try:
        if template.count(_PORT) != 1:
            raise ValueError("Expected a port placeholder")
        canonical_web_origin(template.replace(_PORT, "43741"))
    except (RemoteError, ValueError):
        raise RemoteError(
            "invalid_web_ide_proxy",
            "此 IDE 需要独立的私有 HTTPS 转发地址。请让管理员配置含 {{port}} 的转发地址模板。",
            {"setting": "RMG_WEB_IDE_PROXY_URI", "example": "https://{{port}}.workspace.example.com"},
        ) from None

    port = (await client.call("server.ui.web.prepare", {}))["port"]
    expected = canonical_web_origin(template.replace(_PORT, str(port)))
    _show_guide(port, expected)
    while True:
        try:
            address = input("转发地址 > ").strip()
        except EOFError:
            address = ""
        if not address:
            raise RemoteError("web_ide_open_cancelled", "已退出控制台打开引导。")
        try:
            origin = canonical_web_origin(address)
        except RemoteError:
            guidance = "你复制的是本地地址。" if _local_address(address) else "请输入私有 HTTPS 转发地址。"
            print(f"{guidance}请回到「端口」面板，复制 {port} 那一行的 HTTPS 地址。", flush=True)
            continue
        if origin != expected:
            print(f"这个地址与当前 IDE 的转发不匹配。请复制端口 {port} 所在行的地址。", flush=True)
            continue
        return await client.call("server.ui.web.open", {"port": port, "origin": origin})

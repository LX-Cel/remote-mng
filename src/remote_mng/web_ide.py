"""Guide a browser IDE user through its private port-forwarding UI."""

from __future__ import annotations

import os
import re
from ipaddress import IPv6Address
from urllib.parse import urlsplit

from .errors import RemoteError


_PORT = "{{port}}"
_SSH_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")


def configured_proxy_uri():
    return os.environ.get("RMG_WEB_IDE_PROXY_URI", "").strip() or os.environ.get("VSCODE_PROXY_URI", "").strip()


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
    return None


def _show_guide(port, expected):
    print(
        f"控制台已在远程工作区启动。将端口 {port} 转发后即可从浏览器访问。\n\n"
        "1. 打开 VS Code 底部的「端口 / Ports」面板。\n"
        "   找不到时，在命令面板搜索「Ports: Focus on Ports View」。\n"
        f"2. 找到 {port} 这一行。如果还没有，点「添加端口」，输入 {port} 并回车。\n"
        "   确认可见性为「私有」。没有此选项时，确认转发地址受 IDE 登录保护。\n"
        f"3. 在 {port} 这一行，点击 HTTPS 转发地址旁的复制按钮。",
        flush=True,
    )
    if expected:
        print(f"   转发地址应为 {expected}\n\n粘贴该地址并回车。直接回车可取消。", flush=True)
    else:
        print(
            "\n如果面板只提供 /proxy/端口/ 地址，可将这段说明交给平台管理员。\n"
            f"请配置受登录保护的独立 HTTPS 域名，将它转发到本工作区的 127.0.0.1:{port}。\n"
            f"转发地址示例为 https://console-{port}.workspace.example.com/。\n"
            "配置完成后，粘贴端口面板或管理员提供的实际转发地址。直接回车可以返回并选择本机打开。",
            flush=True,
        )


def _local_address(value):
    try:
        host = urlsplit(value if "://" in value else "//" + value).hostname
    except ValueError:
        return False
    return host == "localhost" or host == "::1" or bool(host and host.startswith("127."))


def _ask(prompt):
    try:
        return input(prompt).strip()
    except EOFError:
        raise RemoteError("web_ide_open_cancelled", "已退出控制台打开引导。") from None


def _uses_path_proxy(address):
    try:
        path = urlsplit(address).path
    except ValueError:
        return False
    return _PORT in path or any(part in {"proxy", "absproxy"} for part in path.split("/"))


def _proxy_origin(address):
    try:
        parsed = urlsplit(address)
        if parsed.scheme == "https" and parsed.hostname and parsed.path not in {"", "/"}:
            return parsed.hostname, parsed.port or 443
    except ValueError:
        pass
    return None


def _ssh_destination(value):
    user, at, host = value.rpartition("@")
    if len(value) > 320 or (at and not _SSH_NAME.fullmatch(user)):
        return False
    if _SSH_NAME.fullmatch(host):
        return True
    try:
        IPv6Address(host)
    except ValueError:
        return False
    return "%" not in host


async def _local_forward(client):
    while True:
        host = _ask("SSH 主机或别名（回车使用桌面 VS Code，输入 0 返回） > ")
        if host == "0":
            return None
        if not host or _ssh_destination(host):
            return {**await client.call("server.ui", {}), "local_forward": host}
        print("请输入 SSH 主机、已配置的别名或 user@host。", flush=True)


def show_local_forward(result):
    port = urlsplit(result["url"]).port
    host = result["local_forward"]
    if host:
        print(
            "在你的电脑上打开终端，复制并运行下方命令，保持 SSH 连接。\n"
            f"ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:{port}:127.0.0.1:{port} -- {host}",
            flush=True,
        )
    else:
        print(
            "在已连接该工作区的桌面 VS Code Remote SSH 窗口打开「端口 / Ports」面板。\n"
            f"添加远程端口 {port}，并确认本地转发地址为 127.0.0.1:{port}。\n"
            f"如果本地端口被自动改了，选择「更改本地端口」并填回 {port}。",
            flush=True,
        )
    print("转发建立后，把下方完整链接粘贴到你电脑的浏览器地址栏。请仅自己使用。", flush=True)
    print(result["url"], flush=True)


async def _open_private(client, template, same_origins):
    from .web_console import canonical_web_origin

    port = (await client.call("server.ui.web.prepare", {}))["port"]
    expected = canonical_web_origin(template.replace(_PORT, str(port))) if template else None
    _show_guide(port, expected)
    while True:
        address = _ask("转发地址 > " if expected else "转发地址（回车返回） > ")
        if not address:
            if expected:
                raise RemoteError("web_ide_open_cancelled", "已退出控制台打开引导。")
            return None
        if _uses_path_proxy(address):
            print("这个地址仍使用同域路径转发。请复制独立的 HTTPS 地址，或按回车返回。", flush=True)
            continue
        try:
            origin = canonical_web_origin(address)
        except RemoteError:
            guidance = "你复制的是本地地址。" if _local_address(address) else "请输入私有 HTTPS 转发地址。"
            print(f"{guidance}请回到「端口」面板，复制 {port} 那一行的 HTTPS 地址。", flush=True)
            continue
        parsed = urlsplit(origin)
        if (parsed.hostname, parsed.port or 443) in same_origins:
            print("这个地址与 Web IDE 共用同一个 HTTPS 入口。请使用独立转发地址。", flush=True)
            continue
        if expected and origin != expected:
            print(f"这个地址与当前 IDE 的转发不匹配。请复制端口 {port} 所在行的地址。", flush=True)
            continue
        if not expected:
            print(f"将使用 {origin} 打开控制台。", flush=True)
            confirmed = _ask(f"确认这个独立转发由你或管理员配置，受登录保护，并指向端口 {port}？[y/N] > ")
            if confirmed.lower() != "y":
                return None
        return await client.call("server.ui.web.open", {"port": port, "origin": origin})


async def maybe_open_web_ide(client, *, requested, interactive):
    if not interactive:
        if requested:
            raise RemoteError("invalid_arguments", "Web IDE 引导需要交互终端。请在终端执行 rmg ui --web-ide。")
        return None
    template = _proxy_template(requested) or ""
    if not template and not requested:
        return None

    from .web_console import canonical_web_origin

    same_origins = {
        _proxy_origin(value) for value in (template, os.environ.get("VSCODE_PROXY_URI", ""))
    }
    if template.count(_PORT) == 1:
        try:
            sample = urlsplit(canonical_web_origin(template.replace(_PORT, "43741")))
        except RemoteError:
            pass
        else:
            if (sample.hostname, sample.port or 443) not in same_origins:
                return await _open_private(client, template, same_origins)

    if _uses_path_proxy(template):
        print("当前 IDE 使用同域路径转发。请选择打开控制台的方式。", flush=True)
    else:
        print("当前 IDE 需要配置转发。请选择打开控制台的方式。", flush=True)
    while True:
        print("1  在本机浏览器打开   SSH 或桌面 VS Code\n"
              "2  在 Web IDE 内打开  独立的私有 HTTPS 转发", flush=True)
        choice = _ask("打开方式 [1/2，回车退出] > ")
        if not choice:
            raise RemoteError("web_ide_open_cancelled", "已退出控制台打开引导。")
        if choice == "1":
            result = await _local_forward(client)
        elif choice == "2":
            result = await _open_private(client, None, same_origins)
        else:
            print("请输入 1 或 2，或直接回车退出。", flush=True)
            continue
        if result is not None:
            return result

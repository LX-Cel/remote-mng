"""Static SSH destinations. Do not invoke ssh or evaluate commands from config."""
from __future__ import annotations

from fnmatch import fnmatchcase
import getpass
from ipaddress import IPv6Address
from pathlib import Path
import re
import shlex

from .device_names import script_name
from .errors import RemoteError


def _invalid(message="只支持 SSH 别名、user@host 和 ssh 的 -p、-l、-i、-J 连接参数。"):
    # A paste from a shell may accidentally include secrets. Never echo it.
    return RemoteError("invalid_ssh_connection", message)


def _words(line):
    lexer = shlex.shlex(line, posix=True)
    lexer.whitespace_split = True
    lexer.escape = ""  # Keep Windows paths intact.
    return list(lexer)


def _directives(paths=None):
    """Read bounded, local config files. Includes are confined to ~/.ssh."""
    base = Path.home() / ".ssh"
    budget = 1024 * 1024
    files = 0

    def read(path, depth):
        nonlocal budget, files
        files += 1
        if depth > 8 or files > 64 or not path.is_file():
            raise _invalid("SSH 配置无法读取、文件过多或嵌套过深，请手动填写。")
        with path.open("rb") as stream:
            raw = stream.read(budget + 1)
        budget -= len(raw)
        if budget < 0:
            raise _invalid("SSH 配置超过 1 MiB，请手动填写。")
        conditional = False
        for line in raw.decode("utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, _, rest = re.sub(r"^(\w+)\s*=\s*", r"\1 ", line, count=1).replace("\t", " ").partition(" ")
            key = key.lower()
            if key != "include":
                conditional |= key in {"host", "match"}
                yield key, rest.strip()
                continue
            if conditional:
                # Flattening a conditional Include can silently apply a
                # different host's address or credentials to this alias.
                raise _invalid("暂不支持 Host 或 Match 下的 Include，请手动核对实际端点。")
            for pattern in _words(rest):
                pattern = pattern.removeprefix("~/.ssh/")
                parent = Path(pattern).parent
                if (Path(pattern).anchor or ".." in Path(pattern).parts or "**" in pattern or "$" in pattern
                        or "%" in pattern or re.search(r"[?*\[]", str(parent))
                        or not (base / parent).resolve().is_relative_to(base.resolve())):
                    raise _invalid("仅支持 ~/.ssh 内的相对 Include，请手动配置此设备。")
                matches = []
                for included in base.glob(pattern):
                    if not included.resolve().is_relative_to(base.resolve()) or len(matches) >= 64:
                        raise _invalid("Include 超出 ~/.ssh 或文件过多，请手动配置此设备。")
                    matches.append(included)
                for included in sorted(matches):
                    yield from read(included, depth + 1)

    try:
        if paths is None:
            paths = [base / "config"] if (base / "config").is_file() else []
        result = []
        for path in paths:
            if str(path).replace("\\", "/").startswith("//"):
                raise _invalid("请使用本机 SSH 配置。")
            result.extend(read(Path(path).expanduser(), 0))
        return result
    except (OSError, ValueError, RuntimeError):
        raise _invalid("无法读取 SSH 配置，请检查文件和编码，或改为手动填写。") from None


def _options(entries, alias, *, port_only=False):
    config = {}
    active = True
    for key, text in entries:
        if key == "host":
            patterns = _words(text.lower())
            matches = [pattern for pattern in patterns if fnmatchcase(alias.lower(), pattern.removeprefix("!"))]
            active = bool(matches) and not any(item.startswith("!") for item in matches)
        elif key == "match":
            raise _invalid("SSH 配置包含动态 Match 规则。请核对实际地址并手动填写端口。")
        elif not active or port_only and key != "port":
            continue
        elif key in {"proxycommand", "remotecommand", "localcommand", "hostkeyalias", "knownhostscommand",
                     "canonicalizehostname", "certificatefile", "identityagent", "pkcs11provider"}:
            if text.lower() not in {"none", "no"}:
                raise _invalid("存在无法静态还原的 SSH 命令、身份或路由设置，请手动核对配置。")
        elif key in {"hostname", "user", "port", "identityfile", "userknownhostsfile", "proxyjump"}:
            parts = _words(text)
            if len(parts) != 1:
                raise _invalid("无法确认 SSH 配置项，请手动核对地址和密钥设置。")
            if key == "identityfile":
                config.setdefault(key, []).append(parts[0])
            else:
                config.setdefault(key, parts[0])
    return config


def _port(value):
    if not re.fullmatch(r"[0-9]{1,5}", str(value)) or not 1 <= int(value) <= 65535:
        raise _invalid("SSH 端口应该是 1 到 65535 之间的整数。")
    return int(value)


def endpoint_port(target):
    """An explicit port wins. Pin the effective default when saving a target."""
    if target.get("port") is not None:
        return target["port"]
    if target.get("protocol") == "telnet":
        return 23
    paths = target.get("ssh_config")
    if paths is None and (target.get("jump") or target.get("proxy")):
        return 22  # connect_ssh disables implicit config with explicit routes.
    try:
        opts = _options(_directives(paths), target["host"], port_only=True)
        return _port(opts.get("port", 22))
    except ValueError:
        raise _invalid("SSH 配置格式有误，请手动指定端口。") from None


def _host(value):
    if ":" in value:
        if "%" in value and not re.fullmatch(r"[\w.-]{1,63}", value.split("%", 1)[1]):
            raise _invalid()
        IPv6Address(value)
    elif not re.fullmatch(r"[\w.][\w.-]{0,252}", value):
        raise _invalid()
    return value


def _local_path(path):
    if (not (path.startswith("~/") or Path(path).is_absolute()) or "%" in path or "$" in path
            or path.replace("\\", "/").startswith("//") or any(ord(c) < 32 for c in path)):
        raise _invalid("密钥和指纹文件请填写本机绝对路径或 ~/ 路径。")
    return path


def _endpoint(destination, overrides, entries, *, jump=False):
    username, _, address = destination.rpartition("@")
    if jump and (address.count(":") == 1 or "]:" in address):
        address, port = address.rsplit(":", 1)
        overrides["port"] = _port(port)
    alias = _host(address[1:-1] if address.startswith("[") and address.endswith("]") else address)
    if (username and "user" in overrides) or (not username and "@" in destination):
        raise _invalid()
    opts = {**_options(entries, alias), **overrides}
    try:
        user = username or opts.get("user") or getpass.getuser()
    except (ImportError, KeyError, OSError):
        raise _invalid("未能读取本机用户名。请用 用户名@地址 指定 SSH 账号。") from None
    if not re.fullmatch(r"[\w.][\w.@\\'-]{0,127}", user):
        raise _invalid("请核对 SSH 用户名。")
    host = _host(opts.get("hostname", alias).replace("%h", alias))
    config = {"protocol": "ssh", "host": host, "username": user, "port": _port(opts.get("port", 22)),
              "ssh_config": []}  # Freeze the reviewed destination, including the hop.
    if "identityfile" in opts:
        config["client_keys"] = [_local_path(path) for path in opts["identityfile"]]
    if "userknownhostsfile" in opts:
        config["known_hosts"] = _local_path(opts["userknownhostsfile"])
    hop = opts.get("proxyjump")
    if hop and hop.lower() != "none":
        if jump or "," in hop:
            raise _invalid("仅支持一层 SSH 跳板，请手动检查连接路径。")
        config["jump"] = _endpoint(hop, {}, entries, jump=True)[1]
    return alias, config


def preview_ssh(connection: str | None = None):
    """Never read private keys, probe the network, or save anything."""
    entries = _directives()
    try:
        if connection is None:
            names = sorted({word for key, value in entries if key == "host" for word in _words(value)
                            if re.fullmatch(r"[\w.][\w.-]{0,79}", word)}, key=str.casefold)
            return {"aliases": names[:500], "truncated": len(names) > 500}
        if (not isinstance(connection, str) or len(connection) > 4096
                or re.search(r"[\x00-\x1f\x60\x7f;&|$<>#]", connection)):
            raise _invalid()
        tokens = _words(connection)
        options = {}
        if tokens and tokens[0] in {"ssh", "ssh.exe"}:
            tokens.pop(0)
            destination = None
            while tokens:
                flag = tokens.pop(0)
                if not flag.startswith("-"):
                    if destination is not None:
                        raise _invalid()
                    destination = flag
                    continue
                key = {"-p": "port", "-l": "user", "-i": "identityfile", "-J": "proxyjump"}.get(flag[:2])
                if not key or not (flag[2:] or tokens) or key != "identityfile" and key in options:
                    raise _invalid()
                value = flag[2:] or tokens.pop(0)
                if key == "identityfile":
                    options.setdefault(key, []).append(value)
                else:
                    options[key] = value
            tokens = [destination] if destination else []
        if len(tokens) != 1:
            raise _invalid()
        alias, config = _endpoint(tokens[0], options, entries)
        return {"name": script_name(alias), "config": config}
    except (ValueError, OSError):
        raise _invalid() from None


def preview_connection(connection):
    """Parse a single destination locally. Telnet opens a plain, unauthenticated terminal."""
    if (not isinstance(connection, str) or not 1 <= len(connection) <= 4096
            or any(not ch.isprintable() for ch in connection)):
        raise _invalid("请填写一行地址、SSH 命令或 Telnet 地址。")
    line = connection.strip()
    telnet = re.fullmatch(r"telnet(?: +|://)(\[[\w:.%+-]+\]|[\w.-]+)(?:[ :](\d+))?", line, re.I)
    if telnet:
        try:
            host = _host(telnet[1].removeprefix("[").removesuffix("]"))
            port = _port(telnet[2] or 23)
        except (RemoteError, ValueError):
            raise _invalid("请检查 Telnet 地址和端口。") from None
        return {"name": script_name(host),
                "config": {"protocol": "telnet", "host": host, "port": port, "login_steps": []}}
    simple = re.fullmatch(r"((?:[\w.\\-]+@)?(?:\[[\w:.%+-]+\]|[\w.-]+)):(\d+)", line)
    if simple:
        line = f"ssh -p {_port(simple[2])} {simple[1]}"
    return preview_ssh(line)

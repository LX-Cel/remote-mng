"""Machine-local CLI bindings. Project and workflow data never select an executable."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import secrets
import shlex
from pathlib import Path

from .config import atomic_json
from .errors import RemoteError
from .runtime import external_environment

MODES = ("batch", "interactive")
PRESETS = {
    "claude": ("Claude Code", "claude", "-p"),
    "codex": ("Codex", "codex", "exec --ephemeral --ignore-user-config --sandbox read-only --skip-git-repo-check -"),
    "dsh": ("DeepSeek Harness", "dsh", "headless --permission-mode read-only --approval-policy never -"),
}
WSL = os.name == "posix" and bool(os.environ.get("WSL_DISTRO_NAME"))
ENVIRONMENT = "WSL " + os.environ["WSL_DISTRO_NAME"] if WSL else platform.system()
_SECRET = re.compile(r"(?:api[-_]?key|access[-_]?key|password|token|secret|authorization|passphrase)\b|sk-[\w-]{10}", re.I)
_BLOCK_ENV = re.compile(r"(?:RMG_|_?PYI|PYTHON|LD_|DYLD_|NODE_OPTIONS|BASH_ENV|COMSPEC|PATH$|ENV$|HOME$)", re.I)


def require(ok, message="请核对 Agent 设置。"):
    if not ok:
        raise RemoteError("invalid_params", message)


def split_args(line):
    require(isinstance(line, str) and len(line) <= 3000 and not re.search(r"[\0-\x1f\x7f|;<>\x60&]|\$\(", line),
            "仅支持单个程序和固定参数，不支持 Shell 管道或组合命令。")
    require(not _SECRET.search(line), "请从本机登录或指定环境变量名，不要在命令中填写凭据。")
    if not line.strip():
        return []
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        require(line.count('"') % 2 == 0, "请检查命令中的双引号。")
        parse = ctypes.windll.shell32.CommandLineToArgvW
        parse.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
        parse.restype = ctypes.POINTER(wintypes.LPWSTR)
        count = ctypes.c_int()
        items = parse(line.strip(), ctypes.byref(count))
        require(bool(items))
        try:
            return list(items[:count.value])
        finally:
            ctypes.windll.kernel32.LocalFree(ctypes.cast(items, ctypes.c_void_p))
    try:
        return shlex.split(line)
    except ValueError:
        raise RemoteError("invalid_params", "请检查程序路径和参数中的引号。") from None


def _program(name):
    path = Path(name).expanduser()
    if path.is_absolute():
        if os.name == "nt" and str(path).startswith("\\\\"):
            return None
        return path if path.is_file() and os.access(path, os.X_OK) else None
    require(path.name == name and name not in (".", ".."), "请选择本机绝对路径或输入 PATH 中的程序名。")
    for entry in os.get_exec_path():
        folder = Path(entry)
        if not folder.is_absolute() or (os.name == "nt" and entry.startswith("\\\\")):
            continue
        names = [name]
        if os.name == "nt" and not path.suffix:
            names = [name + suffix for suffix in (".exe", ".com", ".cmd")]
        for candidate in names:
            binary = folder / candidate
            if binary.is_file() and os.access(binary, os.X_OK):
                return binary
    return None


def _identity(argv):
    stamps = []
    for name in argv:
        item = Path(name)
        if item.is_absolute() and not name.startswith("\\\\") and item.is_file():
            info = item.stat()
            stamps.append((str(item.resolve()), info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    return hashlib.sha256(json.dumps([argv, stamps]).encode()).hexdigest()


def inspect_command(command):
    words = split_args(command)
    require(words and words[0] and len(words) <= 64 and "{prompt}" not in command,
            "请输入启动程序。任务占位符只能放在高级设置的参数中。")
    result = dict(path="", available=False, environment=ENVIRONMENT, argv=words, fingerprint="")
    try:
        binary = _program(words[0])
        if not binary:
            return result
        if WSL and re.match(r"^/mnt/[a-z]/", str(binary)) and (
            binary.with_suffix(".cmd").exists() or binary.suffix.lower() in (".exe", ".cmd", ".bat")
        ):
            return result
        prefix = [str(binary.resolve(strict=True))]
        if os.name == "nt" and binary.suffix.lower() not in (".exe", ".com"):
            # Never pass model input through cmd.exe. Resolve standard npm shims directly.
            if binary.suffix.lower() != ".cmd" or binary.stat().st_size > 8192:
                return result
            wrapper = binary.read_text(encoding="utf-8")
            match = re.search(r'"%dp0%\\(node_modules\\[a-zA-Z0-9_@.\\-]+\.m?js)"\s+%\*', wrapper)
            node = binary.parent / "node.exe"
            node = node if node.is_file() else _program("node.exe")
            if not match or not node:
                return result
            script = (binary.parent / match[1]).resolve(strict=True)
            if not script.is_relative_to((binary.parent / "node_modules").resolve()):
                return result
            prefix = [str(node.resolve()), str(script)]
        argv = prefix + words[1:]
        # Keep the launcher's name even when a shim resolves to node.exe.
        label = binary.stem if binary.suffix.lower() in (".exe", ".cmd", ".com") else binary.name
        return dict(result, available=True, path=prefix[0], argv=argv, fingerprint=_identity(argv),
                    suggested_name=label)
    except (OSError, ValueError, RuntimeError):
        return result


def _valid_names(values):
    require(isinstance(values, list) and len(values) <= 12 and all(
        isinstance(name, str) and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,80}", name)
        and not _BLOCK_ENV.match(name) for name in values),
        "只填写要继承的普通环境变量名，不支持加载器、Shell、路径或管理器变量。")
    return sorted(set(values))


def child_environment(profile):
    source = external_environment()
    names = set(("PATH HOME USER USERNAME LOGNAME SHELL TMP TEMP TMPDIR SYSTEMROOT SYSTEMDRIVE WINDIR "
                 "COMSPEC LOCALAPPDATA APPDATA USERPROFILE HOMEDRIVE HOMEPATH PROGRAMDATA PROGRAMFILES "
                 "PROGRAMFILES(X86) PROGRAMW6432 PATHEXT LANG LC_ALL LC_CTYPE TERM COLORTERM XDG_CONFIG_HOME "
                 "XDG_STATE_HOME XDG_DATA_HOME XDG_CACHE_HOME XDG_RUNTIME_DIR WSL_DISTRO_NAME "
                 "HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY SSL_CERT_FILE SSL_CERT_DIR NODE_EXTRA_CA_CERTS "
                 "PYTHONUTF8 PYTHONIOENCODING PYTHONSAFEPATH").split())
    if profile.get("builtin"):
        names.update({"claude": {"CLAUDE_CONFIG_DIR", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY",
                                "ANTHROPIC_MODEL", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN"},
                      "codex": {"CODEX_HOME", "OPENAI_API_KEY", "OPENAI_BASE_URL"},
                      "dsh": {"DSH_HOME", "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL"}}[profile["id"]])
    env = {k: v for k, v in source.items() if k.upper() in names or k in profile.get("env_names", [])}
    env.update(TERM="xterm-256color", COLORTERM="truecolor")
    return env


class Profiles:
    def __init__(self, home):
        self.path = Path(home) / "agent-clis.json"
        self.verified = set()

    def _read(self):
        if not self.path.exists():
            return {"profiles": {}, "default_id": ""}
        try:
            if self.path.is_symlink():
                raise ValueError
            data = json.loads(self.path.read_text("utf-8"))
            if not isinstance(data, dict) or not isinstance(data.get("profiles"), dict):
                raise ValueError
            return data
        except (ValueError, OSError):
            raise RemoteError("invalid_agent_registry", "无法读取本机 Agent 设置，请先检查 agent-clis.json。") from None

    def resolve(self, key, data=None):
        require(isinstance(key, str))
        if key in PRESETS:
            name, command, args = PRESETS[key]
            record = dict(id=key, name=name, command=command, args=args, mode="batch",
                          env_names=[], output="auto", timeout=300, builtin=True)
        else:
            record = (data or self._read())["profiles"].get(key)
            require(record and not record.get("builtin"), "Agent 不存在，请重新选择。")
        resolved = inspect_command(record["command"])
        if not record["builtin"] and record.get("fingerprint") != resolved["fingerprint"]:
            resolved.update(available=False, changed=True)
        view = dict(record, **resolved, modes=list(MODES))
        view.setdefault("batch_args", record["args"] if record["mode"] == "batch" else "")
        view.setdefault("interactive_args", record["args"] if record["mode"] == "interactive" else "")
        actual = _identity([*split_args(view["batch_args"]), *split_args(view["interactive_args"])])
        if not record["builtin"] and actual != record.get("argv_identity", actual):
            view.update(available=False, changed=True)
        view["argv_identity"] = actual
        view["signature"] = hashlib.sha256(json.dumps(view, sort_keys=True).encode()).hexdigest()
        view["verified_modes"] = [mode for mode in MODES if (view["signature"], mode) in self.verified]
        view["verified"] = view["mode"] in view["verified_modes"]
        return view

    def list(self):
        data = self._read()
        profiles = [self.resolve(key, data) for key in [*PRESETS, *data["profiles"]]]
        return dict(environment=ENVIRONMENT, profiles=profiles, default_id=data.get("default_id", ""))

    def change(self, action, params):
        data = self._read()
        key = params.get("id")
        if action == "default":
            require(self.resolve(key, data)["available"], "请先确认程序来源和路径。")
            data["default_id"] = key
        elif action == "remove":
            require(isinstance(key, str) and key in data["profiles"], "只能移除自定义的 Agent 绑定。")
            del data["profiles"][key]
            if key == data.get("default_id"):
                data["default_id"] = ""
        else:
            require(action == "save" and params.get("confirmed") is True, "请先确认本机程序。")
            require(isinstance(key, (str, type(None))) and (not key or key in data["profiles"]))
            key = key or "custom-" + secrets.token_hex(8)
            require(len(data["profiles"]) < 40 or key in data["profiles"], "自定义 Agent 数量已达上限。")
            info = inspect_command(params.get("command"))
            require(info["available"] and info["fingerprint"] == params.get("fingerprint"),
                    "没有找到程序或程序已变更，请重新核对启动命令。")
            name, mode = params.get("name"), params.get("mode")
            args = params.get("args", "")
            batch = params.get("batch_args", args if mode == "batch" else "")
            interactive = params.get("interactive_args", args if mode == "interactive" else "")
            tokens, extra = split_args(batch), split_args(interactive)
            require(args == (batch if mode == "batch" else interactive), "调用方式与附加参数不一致。")
            require(len(tokens) <= 48 and batch.count("{prompt}") <= 1 and
                    all("{prompt}" not in word or word == "{prompt}" for word in tokens),
                    "请将 {prompt} 作为单独的参数，只填写一次。")
            require(isinstance(name, str) and 0 < len(name.strip()) <= 60 and name.isprintable(), "请填写简短名称。")
            require(mode in MODES and params.get("output", "auto") in ("auto", "text", "json"))
            require(len(extra) <= 48 and "{prompt}" not in interactive, "交互模式请删除任务占位符。")
            timeout = params.get("timeout", 300)
            require(type(timeout) is int and 5 <= timeout <= 3600, "超时时间须为 5 到 3600 秒。")
            require(all(p["id"] == key or p["name"].casefold() != name.strip().casefold()
                        for p in self.list()["profiles"]), "该名称已使用，请换一个。")
            data["profiles"][key] = dict(id=key, name=name.strip(), command=params["command"], args=args,
                mode=mode, batch_args=batch, interactive_args=interactive, argv_identity=_identity(tokens + extra),
                output=params.get("output", "auto"), timeout=timeout, builtin=False,
                fingerprint=info["fingerprint"], env_names=_valid_names(params.get("env_names", [])))
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        require(not self.path.is_symlink() and not self.path.with_suffix(".json.tmp").is_symlink())
        atomic_json(self.path, data)
        return {"profile": self.resolve(key, data)} if action == "save" else self.list()


def launch_argv(profile, mode):
    require(mode in MODES)
    base = profile["argv"].copy()
    if profile["builtin"]:
        if profile["id"] == "claude":
            args = ["--tools", "", "--strict-mcp-config", "--disable-slash-commands",
                    "--settings", '{"disableAllHooks":true}', "--setting-sources", "user"]
            if mode == "batch":
                args.extend(["--no-session-persistence", "--output-format", "text", "-p"])
            return base + args
        if profile["id"] == "codex" and mode == "interactive":
            return base + ["--sandbox", "read-only", "--ask-for-approval", "never"]
        if mode == "interactive":
            return base + ["--permission-mode", "read-only"]
    return base + split_args(profile[mode + "_args"])

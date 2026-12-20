"""Personal Agent connections to one existing local manager."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import sys

from filelock import FileLock, Timeout

from . import __version__, skill_install
from .errors import RemoteError
from .install_files import STABLE_SHELL_LAUNCHER, read_install_marker, safe_install_path, write_install_json
from .runtime import command_prefix, management_home


HOSTS = {"claude-code": "Claude Code", "codex": "Codex", "opencode": "OpenCode", "hermes": "Hermes"}
_CUSTOM = re.compile(r"custom-[a-f0-9]{20}\Z")
_REGISTRY_LIMIT = 256 * 1024


@dataclass
class _Context:
    home: Path
    command: list[str]
    claude_command: list[str]
    marker: dict
    install_dir: Path | None

    def binding(self, host):
        return self.claude_command if host == "claude-code" else self.command

    def bound_command(self):
        return [*self.command, "--home", str(self.home)]


def _validate_launcher(root, relative):
    launcher = root / relative
    record = root / ".remote-mng-launchers.json"
    safe_install_path(launcher)
    safe_install_path(record)
    try:
        hashes = json.loads(record.read_text(encoding="utf-8"))
        if not isinstance(hashes, dict) or not launcher.is_file():
            raise ValueError("Stable launcher or its installed manifest is missing")
        if hashes.get(launcher.name) != hashlib.sha256(launcher.read_bytes()).hexdigest():
            raise ValueError("Stable launcher differs from its installed manifest")
    except (OSError, ValueError) as exc:
        raise RemoteError("agent_launcher_unverified", "Check the remote-mng installation before connecting an Agent",
                          {"path": str(launcher), "reason": str(exc)}) from exc
    return str(launcher)


def _context(home, install_dir):
    # The installed manager is already running from the exact installation
    # this browser represents. Source processes keep their own interpreter.
    isolated = command_prefix()
    executable = Path(isolated[0])
    root = None
    if install_dir is not None:
        root = Path(os.path.abspath(Path(install_dir).expanduser()))
    elif getattr(sys, "frozen", False) and len(executable.parents) > 2 and executable.parents[1].name == "versions":
        root = executable.parents[2]
    if root is None:
        return _Context(management_home(home).expanduser().resolve(), isolated, isolated, {}, None)
    try:
        marker = read_install_marker(root)
        if marker.get("format") != 1 or marker.get("managed_by") != "remote-mng.distribution":
            raise ValueError("Installation marker has unknown ownership")
    except (OSError, ValueError) as exc:
        raise RemoteError("agent_installation_unknown", "Cannot verify the installation that owns this Agent connection",
                          {"install_dir": str(root), "reason": str(exc)}) from exc
    selected = management_home(home or os.environ.get("RMG_HOME") or marker.get("home")).expanduser().resolve()
    shell = _validate_launcher(root, STABLE_SHELL_LAUNCHER)
    if os.name == "nt":
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        launcher = _validate_launcher(root, Path("bin/rmg.ps1"))
        command = [str(powershell), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", launcher]
    else:
        command = ["/bin/sh", shell]
    claude = [shell] if os.name == "nt" else command
    return _Context(selected, command, claude, marker, root)


def _environment():
    system = platform.system()
    distro = os.environ.get("WSL_DISTRO_NAME") if system == "Linux" else None
    return "WSL " + distro if distro else system


def _profiles(claude_dir=None, codex_dir=None):
    user = Path.home()
    opencode = Path(os.environ.get("XDG_CONFIG_HOME") or user / ".config") / "opencode"
    hermes = Path(os.environ.get("HERMES_HOME") or user / ".hermes")
    roots = {"claude-code": claude_dir, "codex": codex_dir if codex_dir is not None else user / ".agents",
             "opencode": opencode, "hermes": hermes}
    return {host: skill_install._paths(root)[1] for host, root in roots.items()}


def discover(home=None, *, install_dir=None, claude_dir=None, codex_dir=None):
    """Detect client executables or individual client settings without running them."""
    marker = {}
    if install_dir is not None:
        try:
            marker = read_install_marker(Path(install_dir).expanduser().absolute())
        except FileNotFoundError:
            pass
    current = home or os.environ.get("RMG_HOME") or marker.get("home")
    records = _registry(current)
    selected_claude = claude_dir if claude_dir is not None else marker.get("claude_dir")
    native = _profiles(selected_claude, codex_dir)
    profiles = _locations(records, selected_claude, codex_dir)
    detection = {
        "claude-code": ("claude", [native["claude-code"].parent / "settings.json", Path.home() / ".claude.json"]),
        "codex": ("codex", [Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"]),
        "opencode": ("opencode", [native["opencode"].parent / name for name in ("opencode.json", "opencode.jsonc", "cli.json")]),
        "hermes": ("hermes", [native["hermes"].parent / "config.yaml"]),
    }
    rows = []
    for host, label in HOSTS.items():
        program, configs = detection[host]
        shared_with = _shared_with(profiles, host, profiles[host])
        if host == "claude-code" and profiles[host] == Path.home() / ".claude" / "skills":
            # OpenCode also reads the default Claude-compatible folder, even
            # when its own explicit selection targets another directory.
            shared_with = sorted({*shared_with, "opencode"})
        rows.append({"id": host, "label": label, "detected": bool(shutil.which(program)
                     or any(path.is_file() for path in configs)), "skills_dir": str(profiles[host]),
                     "shared_with": shared_with})
    return rows


def _local_directory(value):
    raw = os.fspath(value) if isinstance(value, (str, Path)) else ""
    if not raw or not raw.strip() or any(ord(c) < 32 or ord(c) == 127 for c in raw):
        raise RemoteError("invalid_skill_path", "Choose a nonempty local Skill directory")
    try:
        directory = Path(raw).expanduser()
    except RuntimeError as exc:
        raise RemoteError("invalid_skill_path", "The user home in the Skill directory could not be resolved") from exc
    unsafe_windows_path = os.name == "nt" and (
        directory.drive.startswith("\\\\") or any(
            part[-1:] in {".", " "} or any(ch in part for ch in ':*?"<>|')
            or part.split(".", 1)[0].upper() in skill_install._RESERVED
            for part in directory.parts[1:]
        )
    )
    if not directory.is_absolute() or directory == directory.parent or ".." in directory.parts or unsafe_windows_path:
        raise RemoteError("invalid_skill_path", "Use an absolute local Skill directory below the filesystem root",
                          {"path": raw})
    return directory


def validate_skill_dir(value, *, home=None, install_dir=None):
    """Normalize a Skill parent for preview; the parent may not exist yet."""
    directory = _local_directory(value)
    target = directory / skill_install.SKILL_NAME
    for protected in (home, install_dir):
        if protected is None:
            continue
        protected = Path(protected).expanduser().resolve()
        if target.is_relative_to(protected) or protected.is_relative_to(target):
            raise RemoteError("invalid_skill_path", "The Skill directory overlaps remote-mng's program or state directory",
                              {"path": str(target), "protected": str(protected)})
    try:
        skill_install._safe_chain(directory, directory=True)
    except OSError as exc:
        raise RemoteError("invalid_skill_path", "Could not inspect the requested local Skill directory",
                          {"path": str(directory), "reason": str(exc)}) from exc
    return directory


def bindings_registry_path(home):
    return management_home(home).expanduser().resolve() / "agent-skills.json"


def _custom_id(directory):
    key = os.path.normcase(str(directory)).encode("utf-8")
    return "custom-" + hashlib.sha256(key).hexdigest()[:20]


def _registry(home):
    path = bindings_registry_path(home)
    safe_install_path(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return {}
    try:
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > _REGISTRY_LIMIT:
            raise ValueError("Expected a bounded, unlinked registry file")
        with path.open("rb") as source:
            data = json.loads(source.read(_REGISTRY_LIMIT + 1))
        if not isinstance(data, dict) or data.get("format") != 1 or not isinstance(data.get("bindings"), dict):
            raise ValueError("Unknown Agent registry format")
        records = {}
        for host, directory in data["bindings"].items():
            path_value = _local_directory(directory)
            if host not in HOSTS and host != _custom_id(path_value):
                raise ValueError("Unexpected Agent or inconsistent custom directory")
            records[host] = path_value
        return records
    except (OSError, ValueError, RemoteError) as exc:
        raise RemoteError("invalid_agent_registry", "Resolve the local Agent registry before changing a connection",
                          {"path": str(path), "reason": str(exc)}) from exc


def _remember(home, records):
    items = {key: str(directory) for key, directory in sorted(records.items())}
    write_install_json(bindings_registry_path(home), {"format": 1, "bindings": items}, max_bytes=_REGISTRY_LIMIT)


def _connection_lock(home):
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = home / "agent-skills.lock"
    skill_install._safe_chain(path)
    if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
        raise RemoteError("unsafe_skill_path", "The Agent registry lock must be an ordinary unlinked file")
    return FileLock(str(path), timeout=10)


def _locations(records, claude_dir, codex_dir):
    profiles = _profiles(claude_dir, codex_dir)
    explicit = {"claude-code": claude_dir, "codex": codex_dir}
    for host, directory in records.items():
        if explicit.get(host) is None:
            profiles[host] = directory
    open_native = profiles["opencode"] / skill_install.SKILL_NAME
    shared = Path.home() / ".agents" / "skills"
    if "opencode" not in records and not os.path.lexists(open_native) and profiles["codex"] == shared:
        # The preview and the eventual write both select the common folder.
        # Existing native installations keep their higher-precedence path.
        profiles["opencode"] = shared
    return profiles


def _same_command(left, right):
    return bool(left and len(left) == len(right) and all(
        skill_install._matches_home(a, b) if Path(a).is_absolute() and Path(b).is_absolute() else a == b
        for a, b in zip(left, right)))


def _legacy(context, host, manifest):
    if host != "claude-code" or not manifest:
        return False
    command = manifest.get("bound_command") or [manifest["bound_python"], "-P", "-m", "remote_mng"]
    if context.install_dir:
        home = context.marker.get("home")
        if not isinstance(home, str) or not skill_install._matches_home(home, str(context.home)):
            return False
        return _same_command(command, context.claude_command) or _same_command(
            command, [str(context.install_dir / STABLE_SHELL_LAUNCHER)])
    # The legacy source Skill did not record --home. Its direct wrapper is
    # verifiable only for the default manager of the same source runtime.
    return context.home == (Path.home() / ".remote-mng").resolve() and _same_command(command, context.command)


def _inspect(context, host, skills):
    custom = host not in HOSTS
    root, _, directory = skill_install._paths(skills_dir=skills)
    skill, manifest = skill_install._inspect(root, skills, directory)
    owner = (manifest or {}).get("agent")
    owned = bool(owner and skill_install._matches_home(owner["home"], str(context.home)))
    owner_host = owner["host"] if owned else "custom" if custom else host
    legacy = owner is None and _legacy(context, host, manifest)
    state, reason = "configured", None
    if skill["integrity"] == "absent":
        state = "not_connected"
    elif skill["integrity"] != "verified":
        state, reason = "needs_attention", "local_files_changed"
    elif not owned and not legacy:
        state, reason = "needs_attention", "another_binding"
    elif not skill["binding_exists"] or (owned and not _same_command(manifest.get("bound_command"), context.binding(owner_host))):
        state, reason = "needs_attention", "launcher_changed"
    elif legacy or skill["package_version"] != __version__:
        # Legacy wrappers are usable but did not pin the manager on each call.
        state, reason = "needs_attention", "refresh_available"
    return ({"id": host, "label": HOSTS.get(host, "自定义 Skill 目录"), "kind": "custom" if custom else "known",
             "state": state, "reason": reason, "skills_dir": str(skills), "skill_dir": str(directory),
             "version": skill["package_version"], "bound_home": owner["home"] if owner else str(context.home) if legacy else None,
             "legacy": legacy, "manageable": state == "not_connected" or
             (skill["integrity"] == "verified" and (owned or legacy)), "issues": skill["issues"]},
            owner_host, manifest)


def _shared_with(profiles, host, skills):
    return [other for other, path in profiles.items() if other != host and path == skills]


def status(home=None, *, install_dir=None, claude_dir=None, codex_dir=None):
    """Inspect managed files without starting the manager or target clients."""
    context = _context(home, install_dir)
    records = _registry(context.home)
    selected_claude = claude_dir if claude_dir is not None else context.marker.get("claude_dir")
    profiles = _locations(records, selected_claude, codex_dir)
    return {"home": str(context.home), "environment": _environment(), "command": context.bound_command(),
            "hosts": [{**_inspect(context, host, skills)[0], "shared_with": _shared_with(profiles, host, skills)}
                      for host, skills in profiles.items()]}


def _mutable_connection(context, host, skills):
    record, owner_host, manifest = _inspect(context, host, skills)
    if not record["manageable"]:
        raise RemoteError("agent_binding_conflict", "This Agent connection cannot be changed safely",
                          {"host": host, "skill_dir": record["skill_dir"], "reason": record["reason"],
                           "bound_home": record["bound_home"], "issues": record["issues"]})
    return record, owner_host, manifest


def _change(home, host, action, *, install_dir=None, claude_dir=None, codex_dir=None, skill_dir=None):
    context = _context(home, install_dir)
    if not isinstance(host, str):
        raise RemoteError("unknown_agent", "Choose a known Agent or a custom Skill directory")
    custom = host not in HOSTS
    if host == "custom":
        skills = validate_skill_dir(skill_dir, home=context.home, install_dir=context.install_dir)
        host = _custom_id(skills)
    elif (custom and not _CUSTOM.fullmatch(host)) or skill_dir is not None:
        raise RemoteError("unknown_agent", "Choose a known Agent or a custom Skill directory")
    else:
        skills = None
    try:
        with _connection_lock(context.home):
            records = _registry(context.home)
            selected_claude = claude_dir if claude_dir is not None else context.marker.get("claude_dir")
            profiles = _locations(records, selected_claude, codex_dir)
            skills = skills if skills is not None else profiles.get(host)
            if skills is None:
                raise RemoteError("unknown_agent", "The selected custom Skill directory is no longer remembered")
            if custom:
                skills = validate_skill_dir(skills, home=context.home, install_dir=context.install_dir)
            if host in records and records[host] != skills:
                raise RemoteError("agent_binding_conflict", "This Agent already has a different recorded Skill directory",
                                  {"host": host, "skills_dir": str(records[host])})
            record, owner_host, manifest = _mutable_connection(context, host, skills)
            if action == "refresh" and (record["state"] == "not_connected" or record["legacy"]):
                return {**record, "shared_with": _shared_with(profiles, host, skills), "action": "skipped"}
            options = {"skills_dir": skills, "agent_host": owner_host, "agent_home": context.home,
                       "expected_manifest": manifest}
            if action == "disconnect":
                result = skill_install.uninstall_skill(**options)
                retained = {key: value for key, value in records.items() if value != skills}
                if retained != records:
                    _remember(context.home, retained)
            else:
                if records.get(host) != skills:
                    # Record the selection before writing the Skill. An interrupted
                    # install remains repairable, and an absent file is never restored
                    # automatically by the update worker.
                    _remember(context.home, {**records, host: skills})
                result = skill_install.install_skill(binding=context.binding(owner_host), **options)
            updated = _inspect(context, host, skills)[0]
            return {**updated, "shared_with": _shared_with(profiles, host, skills), "action": result["action"]}
    except Timeout as exc:
        raise RemoteError("skill_busy", "Another Agent setup change is in progress") from exc
    except OSError as exc:
        raise RemoteError("agent_registry_write_failed", "Could not update the local Agent registry",
                          {"home": str(context.home), "reason": str(exc)}) from exc


def connect(home, host, *, install_dir=None, claude_dir=None, codex_dir=None, skill_dir=None):
    return _change(home, host, "connect", install_dir=install_dir, claude_dir=claude_dir, codex_dir=codex_dir,
                   skill_dir=skill_dir)


def disconnect(home, host, *, install_dir=None, claude_dir=None, codex_dir=None, skill_dir=None):
    return _change(home, host, "disconnect", install_dir=install_dir, claude_dir=claude_dir, codex_dir=codex_dir,
                   skill_dir=skill_dir)


def has_refreshable_bindings(home, *, install_dir=None):
    """Check for recorded destinations or v0.27 default Agent bindings."""
    current = management_home(home).expanduser().resolve()
    if os.path.lexists(bindings_registry_path(current)):
        return True
    profiles = _profiles()
    if install_dir is not None:
        try:
            marker = read_install_marker(Path(install_dir).expanduser().absolute())
            profiles = _profiles(marker.get("claude_dir"))
        except (OSError, ValueError, RemoteError):
            pass
    for skills in set(profiles.values()):
        manifest_path = skills / skill_install.SKILL_NAME / skill_install.MANIFEST_NAME
        try:
            skill_install._safe_chain(manifest_path)
            owner = skill_install._read_manifest(manifest_path).get("agent")
        except (OSError, RemoteError):
            continue
        if owner and skill_install._matches_home(owner["home"], str(current)):
            return True
    return False


def refresh(home, *, install_dir=None):
    """Refresh verified bindings at their existing destinations after an upgrade."""
    context = _context(home, install_dir)
    records = _registry(context.home)
    profiles = _locations(records, context.marker.get("claude_dir"), None)
    results, processed = [], set()
    ordered_hosts = dict.fromkeys((*records, *profiles))
    for host in ordered_hosts:
        skills = profiles[host]
        if skills in processed:
            continue
        record, _, manifest = _inspect(context, host, skills)
        owner = (manifest or {}).get("agent")
        if host not in records and not (owner and skill_install._matches_home(owner["home"], str(context.home))):
            continue
        if host not in records and owner and profiles.get(owner["host"]) == skills:
            host = owner["host"]
            record = _inspect(context, host, skills)[0]
        processed.add(skills)
        try:
            results.append(_change(context.home, host, "refresh", install_dir=install_dir))
        except RemoteError as exc:
            results.append({**record, "shared_with": _shared_with(profiles, host, skills), "action": "skipped",
                            "error": exc.as_dict()})
    return results


def instructions(home=None, *, install_dir=None):
    """Export connection instructions. Applying them is the user's choice."""
    context = _context(home, install_dir)
    command = context.bound_command()
    environment = _environment()
    mcp = {"type": "stdio", "command": command[0], "args": [*command[1:], "mcp"]}
    compact = {**mcp, "args": [*mcp["args"], "--compact"]}
    argv = json.dumps(command, ensure_ascii=False)
    prompt = (
        f"请在 {environment} 中使用已安装的 remote-mng 完成我的任务。"
        f"每次调用沿用下面的 JSON 参数数组。\n{argv}\n"
        "目标明确时直接追加 --json run 设备名 命令。未指定设备时用 --json target list 查找。"
        "当前对话沿用同一个 --client-id。执行结果待核实时按原请求查询。"
        "按任务成功条件核对退出码、实际输出和目标状态。"
        "提交成功不代表业务成功，证据不足时报告待核实，不重放可能已生效的操作。"
    )
    return {"home": str(context.home), "environment": environment, "command": command, "prompt": prompt,
            "compact_mcp_config": json.dumps({"mcpServers": {"remote-mng": compact}}, ensure_ascii=False, indent=2),
            "mcp": mcp, "mcp_config": json.dumps({"mcpServers": {"remote-mng": mcp}}, ensure_ascii=False, indent=2)}

"""Personal Agent connections to one existing local manager."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import platform
import sys

from . import __version__, skill_install
from .errors import RemoteError
from .install_files import STABLE_SHELL_LAUNCHER, read_install_marker, safe_install_path
from .runtime import command_prefix, management_home


HOSTS = {"claude-code": "Claude Code", "codex": "Codex"}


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


def _profile(context, host, claude_dir, codex_dir):
    if host == "claude-code":
        chosen = claude_dir if claude_dir is not None else context.marker.get("claude_dir")
    elif host == "codex":
        chosen = codex_dir if codex_dir is not None else Path.home() / ".agents"
    else:
        raise RemoteError("unknown_agent", "Select Claude Code or Codex for automatic setup", {"host": host})
    return skill_install._paths(chosen)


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


def _inspect(context, host, claude_dir, codex_dir):
    root, skills, directory = _profile(context, host, claude_dir, codex_dir)
    skill, manifest = skill_install._inspect(root, skills, directory)
    owner = (manifest or {}).get("agent")
    owned = bool(owner and owner["host"] == host and skill_install._matches_home(owner["home"], str(context.home)))
    legacy = owner is None and _legacy(context, host, manifest)
    state, reason = "configured", None
    if skill["integrity"] == "absent":
        state = "not_connected"
    elif skill["integrity"] != "verified":
        state, reason = "needs_attention", "local_files_changed"
    elif not owned and not legacy:
        state, reason = "needs_attention", "another_binding"
    elif not skill["binding_exists"] or (owned and not _same_command(manifest.get("bound_command"), context.binding(host))):
        state, reason = "needs_attention", "launcher_changed"
    elif legacy or skill["package_version"] != __version__:
        # Legacy wrappers are usable but did not pin the manager on each call.
        state, reason = "needs_attention", "refresh_available"
    return ({"id": host, "label": HOSTS[host], "state": state, "reason": reason, "skill_dir": str(directory),
             "version": skill["package_version"], "bound_home": owner["home"] if owner else str(context.home) if legacy else None,
             "legacy": legacy, "manageable": state == "not_connected" or
             (skill["integrity"] == "verified" and (owned or legacy)), "issues": skill["issues"]},
            (root, manifest))


def status(home=None, *, install_dir=None, claude_dir=None, codex_dir=None):
    """Inspect managed files without starting the manager or target clients."""
    context = _context(home, install_dir)
    return {"home": str(context.home), "environment": _environment(), "command": context.bound_command(),
            "hosts": [_inspect(context, host, claude_dir, codex_dir)[0] for host in HOSTS]}


def _mutable_connection(context, host, claude_dir, codex_dir):
    record, (root, manifest) = _inspect(context, host, claude_dir, codex_dir)
    if not record["manageable"]:
        raise RemoteError("agent_binding_conflict", "This Agent connection cannot be changed safely",
                          {"host": host, "skill_dir": record["skill_dir"], "reason": record["reason"],
                           "bound_home": record["bound_home"], "issues": record["issues"]})
    return root, manifest


def connect(home, host, *, install_dir=None, claude_dir=None, codex_dir=None):
    context = _context(home, install_dir)
    root, manifest = _mutable_connection(context, host, claude_dir, codex_dir)
    result = skill_install.install_skill(root, binding=context.binding(host), agent_host=host, agent_home=context.home,
                                         expected_manifest=manifest)
    return {**_inspect(context, host, claude_dir, codex_dir)[0], "action": result["action"]}


def disconnect(home, host, *, install_dir=None, claude_dir=None, codex_dir=None):
    context = _context(home, install_dir)
    root, manifest = _mutable_connection(context, host, claude_dir, codex_dir)
    result = skill_install.uninstall_skill(root, agent_host=host, agent_home=context.home, expected_manifest=manifest)
    return {**_inspect(context, host, claude_dir, codex_dir)[0], "action": result["action"]}


def instructions(home=None, *, install_dir=None):
    """Export connection instructions. Applying them is the user's choice."""
    context = _context(home, install_dir)
    command = context.bound_command()
    environment = _environment()
    mcp = {"type": "stdio", "command": command[0], "args": [*command[1:], "mcp"]}
    argv = json.dumps(command, ensure_ascii=False)
    prompt = (
        f"请在 {environment} 中使用已安装的 remote-mng 完成我的任务。"
        f"每次调用沿用下面的 JSON 参数数组。\n{argv}\n"
        "先追加 --json target list 确认设备，按需要查 --help。普通远程命令用 session run。"
        "当前对话沿用同一个 --client-id。执行结果待核实时按原请求查询。"
    )
    return {"home": str(context.home), "environment": environment, "command": command, "prompt": prompt,
            "mcp": mcp, "mcp_config": json.dumps({"mcpServers": {"remote-mng": mcp}}, ensure_ascii=False, indent=2)}

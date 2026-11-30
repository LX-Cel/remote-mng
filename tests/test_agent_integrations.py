"""The Agent onboarding commands own their Skill files and select one manager."""

import json
import os
from pathlib import Path

import pytest

from remote_mng import __version__, agent_integrations as agents, skill_install
from remote_mng.distribution import _launchers
from remote_mng.errors import RemoteError
from remote_mng.install_files import INSTALL_MARKER, STABLE_SHELL_LAUNCHER, write_install_json


@pytest.fixture
def agent_paths(tmp_path):
    return {
        "home": tmp_path / "manager's state 目录",
        "claude_dir": tmp_path / "Claude profile",
        "codex_dir": tmp_path / "Codex profile",
    }


def _hosts(paths):
    return {host["id"]: host for host in agents.status(**paths)["hosts"]}


def test_status_and_generic_connection_instructions_are_read_only(agent_paths):
    home = agent_paths["home"]
    assert {item["state"] for item in _hosts(agent_paths).values()} == {"not_connected"}
    instructions = agents.instructions(home)
    command = instructions["command"]
    assert command[-2:] == ["--home", str(home)]
    assert json.dumps(command, ensure_ascii=False) in instructions["prompt"]
    assert "--client-id" in instructions["prompt"]
    assert json.loads(instructions["mcp_config"]) == {"mcpServers": {"remote-mng": {
        "type": "stdio", "command": command[0], "args": [*command[1:], "mcp"],
    }}}
    assert not any(path.exists() for path in agent_paths.values())


def test_host_connections_are_independent_and_preserve_personal_guidance(agent_paths):
    claude_user = agent_paths["claude_dir"] / "remote-mng" / "USER.md"
    claude_user.parent.mkdir(parents=True)
    claude_user.write_bytes("个人说明\n".encode())
    claude = agents.connect(host="claude-code", **agent_paths)
    codex = agents.connect(host="codex", **agent_paths)
    assert claude["state"] == codex["state"] == "configured"
    assert claude["version"] == codex["version"] == __version__
    assert agents.connect(host="codex", **agent_paths)["action"] == "unchanged"
    claude_skill, codex_skill = Path(claude["skill_dir"]), Path(codex["skill_dir"])
    assert "<SKILL_BASE_DIR>/scripts/rmg.sh" in (claude_skill / "SKILL.md").read_text(encoding="utf-8")
    assert "--home" in (claude_skill / "scripts/rmg.sh").read_text(encoding="utf-8")
    usage = (codex_skill / "SKILL.md").read_text(encoding="utf-8").split("```json\n", 1)[1].split("\n", 1)[0]
    assert json.loads(usage)[-2:] == ["--home", str(agent_paths["home"])]
    assert "bash" not in json.loads(usage)
    assert "{{RMG_" not in (codex_skill / "SKILL.md").read_text(encoding="utf-8")
    assert agents.disconnect(host="claude-code", **agent_paths)["state"] == "not_connected"
    assert _hosts(agent_paths)["codex"]["state"] == "configured"
    assert claude_user.read_bytes() == "个人说明\n".encode()
    assert not agent_paths["home"].exists()


def test_different_managers_and_locally_changed_files_are_protected(agent_paths, tmp_path):
    claude = agents.connect(host="claude-code", **agent_paths)
    file = Path(claude["skill_dir"]) / "SKILL.md"
    installed = file.read_bytes()
    other = {**agent_paths, "home": tmp_path / "different manager"}
    assert _hosts(other)["claude-code"]["reason"] == "another_binding"
    for change in (agents.connect, agents.disconnect):
        with pytest.raises(RemoteError) as foreign:
            change(host="claude-code", **other)
        assert foreign.value.code == "agent_binding_conflict"
        assert file.read_bytes() == installed
    file.write_bytes(b"local instructions")
    assert _hosts(agent_paths)["claude-code"]["reason"] == "local_files_changed"
    for change in (agents.connect, agents.disconnect):
        with pytest.raises(RemoteError) as edited:
            change(host="claude-code", **agent_paths)
        assert edited.value.code == "agent_binding_conflict"
        assert file.read_bytes() == b"local instructions"


def test_verified_legacy_claude_profile_is_adopted_with_its_manager(agent_paths, tmp_path, monkeypatch):
    root = tmp_path / "standalone install"
    root.mkdir()
    home, claude_dir = agent_paths["home"], agent_paths["claude_dir"]
    write_install_json(root / INSTALL_MARKER, {
        "format": 1, "managed_by": "remote-mng.distribution", "home": str(home),
        "claude_dir": str(claude_dir),
    })
    cli = _launchers(root, home)
    legacy_cli = [str(root / STABLE_SHELL_LAUNCHER)]
    skill_install.install_skill(claude_dir, binding=legacy_cli)
    paths = {"home": home, "install_dir": root, "codex_dir": agent_paths["codex_dir"]}
    legacy = _hosts(paths)["claude-code"]
    assert legacy["legacy"] is True
    assert legacy["reason"] == "refresh_available"
    assert Path(legacy["skill_dir"]).parent.parent == claude_dir
    assert _hosts({**paths, "home": tmp_path / "different manager"})["claude-code"]["manageable"] is False
    owned = agents.connect(host="claude-code", **paths)
    assert owned["state"] == "configured"
    assert owned["legacy"] is False
    # The legacy upgrade path can still refresh the Skill and keeps its owner.
    claude_cli = legacy_cli if os.name == "nt" else cli
    result = skill_install.install_skill(claude_dir, binding=claude_cli)
    assert result["agent"] == {"host": "claude-code", "home": str(home)}
    monkeypatch.setenv("RMG_HOME", str(tmp_path / "environment manager"))
    assert agents.instructions(install_dir=root)["command"] == [*cli, "--home", str(tmp_path / "environment manager")]
    assert agents.instructions(home, install_dir=root)["command"] == [*cli, "--home", str(home)]
    monkeypatch.delenv("RMG_HOME")
    assert agents.instructions(install_dir=root)["command"] == [*cli, "--home", str(home)]
    (root / STABLE_SHELL_LAUNCHER).write_bytes(b"local modification")
    with pytest.raises(RemoteError) as changed:
        agents.instructions(install_dir=root)
    assert changed.value.code == "agent_launcher_unverified"


def test_unknown_codex_install_is_preserved(agent_paths):
    foreign = agent_paths["codex_dir"] / "skills" / "remote-mng" / "SKILL.md"
    foreign.parent.mkdir(parents=True)
    foreign.write_bytes(b"custom skill")
    assert _hosts(agent_paths)["codex"]["manageable"] is False
    with pytest.raises(RemoteError, match="cannot be changed safely"):
        agents.connect(host="codex", **agent_paths)
    assert foreign.read_bytes() == b"custom skill"

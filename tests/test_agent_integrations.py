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


@pytest.fixture(autouse=True)
def personal_home(tmp_path, monkeypatch):
    home = tmp_path / "personal profile"
    for name, value in {"HOME": home, "USERPROFILE": home, "XDG_CONFIG_HOME": home / ".config",
                        "HERMES_HOME": home / ".hermes", "CODEX_HOME": home / ".codex",
                        "CLAUDE_CONFIG_DIR": home / ".claude"}.items():
        monkeypatch.setenv(name, str(value))
    monkeypatch.delenv("RMG_HOME", raising=False)
    return home


def _hosts(paths):
    return {host["id"]: host for host in agents.status(**paths)["hosts"]}


def test_status_and_generic_connection_instructions_are_read_only(agent_paths):
    home = agent_paths["home"]
    assert {item["state"] for item in _hosts(agent_paths).values()} == {"not_connected"}
    instructions = agents.instructions(home)
    command = instructions["command"]
    assert command[-2:] == ["--home", str(home)]
    prompt = instructions["prompt"]
    assert json.dumps(command, ensure_ascii=False) in prompt
    assert "--client-id" in prompt
    assert all(term in prompt for term in ("成功条件", "退出码", "实际输出", "目标状态"))
    assert "提交成功不代表业务成功" in prompt
    assert "证据不足时报告待核实" in prompt
    assert "按原请求查询" in prompt
    assert json.loads(instructions["mcp_config"]) == {"mcpServers": {"remote-mng": {
        "type": "stdio", "command": command[0], "args": [*command[1:], "mcp"],
    }}}
    assert json.loads(instructions["compact_mcp_config"]) == {"mcpServers": {"remote-mng": {
        "type": "stdio", "command": command[0], "args": [*command[1:], "mcp", "--compact"],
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
    assert not (agent_paths["home"] / "runtime").exists()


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


def test_custom_directory_is_the_parent_remembered_for_repair_and_disconnect(agent_paths, tmp_path, monkeypatch):
    home = agent_paths["home"]
    destination = tmp_path / "other agent's 与空格" / "extensions"
    assert agents.validate_skill_dir(destination, home=home) == destination
    assert not destination.exists()
    installed = agents.connect(home, "custom", skill_dir=destination)
    assert installed["action"] == "installed" and installed["kind"] == "custom"
    assert Path(installed["skills_dir"]) == destination
    skill_dir = destination / "remote-mng"
    assert Path(installed["skill_dir"]) == skill_dir
    assert (skill_dir / "references" / "shell.md").is_file()
    assert not (destination / "skills").exists()
    code = (skill_dir / "SKILL.md").read_text(encoding="utf-8").split("```json\n", 1)[1].split("\n", 1)[0]
    assert json.loads(code)[-2:] == ["--home", str(home)]

    host = installed["id"]
    assert _hosts(agent_paths)[host]["state"] == "configured"
    assert agents.has_refreshable_bindings(home)
    other = tmp_path / "second manager"
    with pytest.raises(RemoteError, match="cannot be changed safely"):
        agents.disconnect(other, "custom", skill_dir=destination)
    contents = (skill_dir / "SKILL.md").read_bytes()

    monkeypatch.setattr(agents, "__version__", "new-release")
    monkeypatch.setattr(skill_install, "__version__", "new-release")
    outcome, = agents.refresh(home)
    assert outcome["action"] == "updated" and outcome["id"] == host
    assert (skill_dir / "SKILL.md").read_bytes() == contents
    assert agents.connect(home, host)["action"] == "unchanged"

    (skill_dir / "SKILL.md").write_bytes(b"local changes")
    outcome, = agents.refresh(home)
    assert outcome["action"] == "skipped" and outcome["reason"] == "local_files_changed"
    assert (skill_dir / "SKILL.md").read_bytes() == b"local changes"
    (skill_dir / "SKILL.md").write_bytes(contents)

    assert agents.disconnect(home, host)["action"] == "uninstalled"
    assert not skill_dir.exists()
    assert host not in _hosts(agent_paths)
    assert agents.refresh(home) == []
    assert not (home / "runtime").exists()


def test_removed_skill_is_not_reinstalled_during_refresh(agent_paths, tmp_path):
    home = agent_paths["home"]
    destination = tmp_path / "any-skills"
    installed = agents.connect(home, "custom", skill_dir=destination)
    skill_install.uninstall_skill(skills_dir=destination, agent_host="custom", agent_home=home)
    outcome, = agents.refresh(home)
    assert outcome["id"] == installed["id"] and outcome["state"] == "not_connected"
    assert not Path(installed["skill_dir"]).exists()
    assert agents.connect(home, installed["id"])["action"] == "installed"


def test_detection_requires_client_specific_evidence(personal_home, monkeypatch):
    monkeypatch.setattr(agents.shutil, "which", lambda name: None)
    shared = personal_home / ".agents" / "skills"
    shared.mkdir(parents=True)
    assert not any(item["detected"] for item in agents.discover())
    codex_config = personal_home / ".codex" / "config.toml"
    codex_config.parent.mkdir()
    codex_config.write_text("", encoding="utf-8")
    monkeypatch.setattr(agents.shutil, "which", lambda name: "/local/bin/hermes" if name == "hermes" else None)
    results = {item["id"]: item for item in agents.discover()}
    assert results["codex"]["detected"] and results["hermes"]["detected"]
    assert not results["opencode"]["detected"]
    assert Path(results["hermes"]["skills_dir"]) == personal_home / ".hermes" / "skills"
    assert "opencode" in results["codex"]["shared_with"]


def test_opencode_reuses_the_existing_codex_directory_when_no_native_copy_exists(tmp_path, personal_home):
    home = tmp_path / "state"
    codex_dir = personal_home / ".agents" / "skills"
    codex = agents.connect(home, "codex")
    opencode = agents.connect(home, "opencode")
    assert opencode["state"] == "configured" and opencode["action"] == "unchanged"
    assert Path(codex["skills_dir"]) == Path(opencode["skills_dir"]) == codex_dir
    assert opencode["shared_with"] == ["codex"]
    assert not (personal_home / ".config" / "opencode" / "skills").exists()
    statuses = _hosts({"home": home})
    assert statuses["codex"]["shared_with"] == ["opencode"]
    assert statuses["codex"]["location_id"] == statuses["opencode"]["location_id"] == "codex"
    assert statuses["codex"]["location_label"] == "Codex、OpenCode"
    assert isinstance(statuses["opencode"]["detected"], bool)
    assert len(agents.refresh(home)) == 1
    assert agents.disconnect(home, "opencode")["shared_with"] == ["codex"]
    assert not Path(codex["skill_dir"]).exists()
    detached = _hosts({"home": home})
    assert detached["codex"]["state"] == "not_connected"
    assert detached["opencode"]["location_id"] == detached["codex"]["id"]


def test_native_opencode_and_hermes_locations_follow_their_profile_configuration(tmp_path, monkeypatch):
    home = tmp_path / "state"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "settings"))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "Hermes profile"))
    skill_install.install_skill(tmp_path / "settings" / "opencode", agent_host="opencode", agent_home=home)
    opencode = agents.connect(home, "opencode")
    hermes = agents.connect(home, "hermes")
    assert Path(opencode["skills_dir"]) == tmp_path / "settings" / "opencode" / "skills"
    assert Path(hermes["skills_dir"]) == tmp_path / "Hermes profile" / "skills"
    assert agents.connect(home, "codex")["shared_with"] == []
    distinct = _hosts({"home": home})
    assert distinct["codex"]["location_id"] != distinct["opencode"]["location_id"]


def test_fresh_opencode_and_codex_preview_share_one_path_without_adopting_unchosen_agent(tmp_path):
    home = tmp_path / "state"
    available = {record["id"]: record for record in agents.discover(home)}
    assert available["codex"]["skills_dir"] == available["opencode"]["skills_dir"]
    assert available["opencode"]["shared_with"] == ["codex"]
    assert not home.exists()
    installed = agents.connect(home, "opencode")
    assert installed["skills_dir"] == available["opencode"]["skills_dir"]
    result, = agents.refresh(home)
    assert result["id"] == "opencode"
    registry = json.loads(agents.bindings_registry_path(home).read_text(encoding="utf-8"))
    assert set(registry["bindings"]) == {"opencode"}


def test_pre_v028_named_binding_can_be_discovered_for_refresh(tmp_path, personal_home):
    home = tmp_path / "existing manager"
    skill_install.install_skill(personal_home / ".agents", agent_host="codex", agent_home=home)
    assert not agents.bindings_registry_path(home).exists()
    assert agents.has_refreshable_bindings(home)
    outcome, = agents.refresh(home)
    assert outcome["id"] == "codex" and outcome["state"] == "configured"
    assert agents.bindings_registry_path(home).is_file()


def test_invalid_custom_paths_are_rejected_before_writes(tmp_path):
    home = tmp_path / "state"
    for invalid in ("relative-dir", str(tmp_path.anchor), str(home / "skills"), "nul\x00path"):
        with pytest.raises(RemoteError, match="directory"):
            agents.connect(home, "custom", skill_dir=invalid)
    assert not home.exists()


@pytest.mark.parametrize("action", ["instructions", "discover", "connect"])
def test_explicit_agent_installation_must_belong_to_this_release(agent_paths, tmp_path, action):
    root = tmp_path / "foreign"
    root.mkdir()
    home = agent_paths["home"]
    write_install_json(root / INSTALL_MARKER, {
        "format": 1, "managed_by": "remote-mng.distribution", "home": str(home),
        "distribution_stamp": "d" * 64,
    })
    _launchers(root, home)
    options = {"host": "claude-code", "claude_dir": agent_paths["claude_dir"]} if action == "connect" else {}
    with pytest.raises(RemoteError) as error:
        getattr(agents, action)(home, install_dir=root, **options)
    assert error.value.code == "distribution_mismatch"
    assert not (agent_paths["claude_dir"] / "skills").exists()

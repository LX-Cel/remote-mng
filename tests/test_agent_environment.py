"""Environment boundaries shared by direct, interactive and help launches."""
import json
import os
from pathlib import Path
import sys

import pytest

from remote_mng.agent_environment import child_environment, device_variables
from remote_mng.agent_profiles import Profiles, confirmed_options, inspect_command
from remote_mng.errors import RemoteError


def test_program_inspection_survives_missing_local_account(monkeypatch):
    def unavailable():
        raise ModuleNotFoundError("pwd")

    monkeypatch.setattr("getpass.getuser", unavailable)
    assert inspect_command("fixture-agent-cli")["username"] == ""


def test_runtime_settings_survive_without_crossing_credential_boundaries():
    ordinary = {"JAVA_HOME": "/opt/jdk", "ACME_HOME": "/opt/公司 开发", "CUSTOM_OPTION": "a=b\nc"}
    hidden = {
        "RMG_HOME", "RMG_AGENT_SUBMIT_ARGV", "REMOTE_MNG_TOKEN", "_PYI_APPLICATION_HOME_DIR",
        "CLAUDE_CODE_OAUTH_TOKEN", "OPENAI_API_KEY", "DEEPSEEK_API_KEY", "ANTHROPIC_BASE_URL",
        "GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY", "SSH_AUTH_SOCK", "SERVICE_PASSWORD", "BASH_ENV",
        "LD_PRELOAD", "LD_LIBRARY_PATH", "NODE_OPTIONS", "PYTHONPATH", "PRIVATE_AGENT_VALUE",
        "BASH_FUNC_x%%", "my_account", "build_slot", "AZURE_DEVOPS_EXT_PAT", "GITHUB_PAT",
        "AZURE_STORAGE_CONNECTION_STRING", "CI_JOB_JWT",
    }
    protected = device_variables({"targets": {"demo": {
        "proxy": {"username_env": "MY_ACCOUNT"}, "login_steps": [{"send_env": "build_slot"}]}}})
    source = {**ordinary, **dict.fromkeys(hidden, "sensitive"), "DB_URL": "db://user:pw@host/db",
              "PIP_INDEX_URL": "https://placeholder@example.invalid", "OTHER": "github_pat_sample",
              "MY_DB": "Endpoint=demo;AccountKey=placeholder"}
    for profile in ({}, {"builtin": True, "id": "codex"}):
        env = child_environment(profile, source, protected=protected)
        assert ordinary.items() <= env.items()
        assert not (hidden - {"OPENAI_API_KEY"}).intersection(env)
        assert not {"DB_URL", "PIP_INDEX_URL", "OTHER", "MY_DB"}.intersection(env)
        assert ("OPENAI_API_KEY" in env) == bool(profile)


def test_legacy_secret_argument_does_not_break_the_entire_catalog(tmp_path):
    registry = Profiles(tmp_path)
    record = {"id": "old", "name": "legacy", "command": "cli --pat github_pat_example", "builtin": False}
    with pytest.raises(RemoteError):
        inspect_command(record["command"])
    registry.path.write_text(json.dumps({"profiles": {"old": record}}))
    result = registry.list()
    assert result["profiles"][0]["id"] == "claude"
    assert not result["profiles"][-1]["available"] and "github_pat_example" not in json.dumps(result)


@pytest.mark.parametrize("key", ["LD_PRELOAD", "BASH_ENV", "NODE_OPTIONS", "RMG_HOME", "SSH_AUTH_SOCK"])
def test_manual_selection_cannot_enable_loader_or_daemon_context(key):
    command = f'"{sys.executable}"'
    with pytest.raises(RemoteError):
        confirmed_options(dict(command=command, confirmed=True, env_names=[key],
                               fingerprint=inspect_command(command)["fingerprint"]))


async def test_live_device_references_override_even_explicit_names(tmp_path, monkeypatch):
    registry = Profiles(tmp_path)
    command = f'"{sys.executable}" --fixed "fixed arg"'
    info = inspect_command(command)
    profile = registry.change("save", dict(command=command, confirmed=True, env_names=["BUILD_SLOT"],
                                           fingerprint=info["fingerprint"]))["profile"]
    monkeypatch.setenv("BUILD_SLOT", "local-setting")
    initial = await registry.launch(profile)
    assert initial.env["BUILD_SLOT"] == "local-setting"
    assert "local-setting" not in repr(initial)
    assert initial.with_args(["--help"]) == [str(Path(sys.executable)), "--fixed", "fixed arg", "--help"]
    assert initial.with_args([])[-1] == "fixed arg"
    (tmp_path / "config.json").write_text(json.dumps({"targets": {"new": {"password_env": "BUILD_SLOT"}}}))
    assert "BUILD_SLOT" not in (await registry.launch(profile)).env


@pytest.mark.skipif(os.name != "posix", reason="Bash startup")
async def test_shell_preserves_explicit_local_variable_and_fixed_arguments(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SHELL", "/bin/bash")
    (tmp_path / ".bashrc").write_text(
        'ACME_LOCAL="shell local"\n'
        'export ACME_MULTILINE=$\'first\\nsecond=2\'\n'
        'alias codeagent="bash --noprofile"\n')
    command = 'codeagent --fixed "two words"'
    info = inspect_command(command)
    profile = confirmed_options(dict(command=command, confirmed=True, env_names=["ACME_LOCAL"],
                                     use_shell=True, fingerprint=info["fingerprint"]))
    launch = await Profiles(tmp_path).launch(profile)
    assert launch.env["ACME_LOCAL"] == "shell local"
    assert launch.env["ACME_MULTILINE"] == "first\nsecond=2"
    assert launch.with_args(["--help"])[1:] == ["--noprofile", "--fixed", "two words", "--help"]

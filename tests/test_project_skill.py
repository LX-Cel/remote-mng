"""Portable skills bind to each member's CLI, never to the authoring machine."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from remote_mng import cli, command_install, skill_install
from remote_mng.errors import RemoteError
from test_skill_install import bash_executable, make_symlink, snapshot


@pytest.fixture
def project(tmp_path, monkeypatch):
    directory = tmp_path / "project's 中文 dir"
    directory.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "personal"))
    monkeypatch.setenv("RMG_HOME", str(tmp_path / "private"))
    monkeypatch.setenv("RMG_INSTALL_ROOT", str(tmp_path / "application"))
    return directory


def test_project_cli_is_deterministic_and_preserves_personal_profile(project, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(project)
    monkeypatch.setattr(cli, "Client", lambda *a, **kw: pytest.fail("project skills must stay local"))
    personal = Path(os.environ["CLAUDE_CONFIG_DIR"])
    installed = skill_install.install_skill()
    extension = Path(installed["user_extension"]["path"])
    extension.parent.mkdir()
    extension.write_bytes(b"personal instructions sentinel")
    before = snapshot(personal)
    monkeypatch.setenv("RMG_CLI", str(tmp_path / "private executable"))

    def call(action, path="."):
        assert cli.main(["skill", action, "--project", str(path), "--json"]) == 0
        return json.loads(capsys.readouterr().out)

    assert call("status")["integrity"] == "absent"
    assert call("uninstall")["action"] == "not_installed"
    assert not (project / ".claude").exists()
    info = call("install")
    directory = project / ".claude" / "skills" / "remote-mng"
    assert info["action"] == "installed" and info["scope"] == "project"
    assert Path(info["skill_dir"]) == directory and info["cli_compatible"]
    assert info["minimum_cli_version"] == info["cli_version"] == skill_install.__version__
    assert call("status")["integrity"] == "verified"
    original = snapshot(directory)
    assert "scripts/prepare.sh" in original and "scripts/prepare.sh" not in snapshot(Path(installed["skill_dir"]))
    assert b"--prepare --offline" in original["SKILL.md"]
    assert original[".gitattributes"] == b"* text eol=lf\n"
    assert list(directory.parent.iterdir()) == [directory]
    manifest = json.loads(original[skill_install.MANIFEST_NAME])
    assert set(manifest) == {"managed_by", "format", "package_version", "files"}
    assert manifest["managed_by"] == "remote-mng.project-skill"
    assert b"<SKILL_BASE_DIR>/scripts/rmg.sh" in original["SKILL.md"]
    content = b"\n".join(original.values())
    for forbidden in ("{{RMG_", str(tmp_path), tmp_path.as_posix(), sys.executable,
                      "personal instructions sentinel", "private executable", "bound_python", "bound_command"):
        assert forbidden.encode() not in content
    assert b"\r" not in content
    assert call("install")["action"] == "unchanged"
    second = tmp_path / "other checkout"
    second.mkdir()
    monkeypatch.setenv("RMG_CLI", str(tmp_path / "other executable"))
    assert snapshot(Path(call("install", second)["skill_dir"])) == original
    (project / ".claude" / "settings.json").write_bytes(b"{}")
    assert call("uninstall")["action"] == "uninstalled"
    assert not directory.exists() and (project / ".claude" / "settings.json").read_bytes() == b"{}"
    assert snapshot(personal) == before and not Path(os.environ["RMG_HOME"]).exists()


def test_project_upgrade_and_older_member_do_not_downgrade(project, monkeypatch):
    monkeypatch.setattr(skill_install, "__version__", "0.9.2")
    install = skill_install.project_skill
    path = Path(install("install", project)["skill_dir"])
    monkeypatch.setattr(skill_install, "__version__", "0.10.0")
    assert install("status", project)["update_available"] is True
    assert install("install", project)["action"] == "updated"
    assert install("status", project)["update_available"] is False
    latest = snapshot(path)
    assert b"0.10.0" in latest["scripts/rmg.sh"] and b"0.10.0" in latest["SKILL.md"]
    assert list(path.parent.iterdir()) == [path]
    for version in ("0.9.99", "0.10.0-rc1"):
        monkeypatch.setattr(skill_install, "__version__", version)
        assert not install("status", project)["cli_compatible"]
        with pytest.raises(RemoteError) as error:
            install("install", project)
        assert error.value.code == "skill_version_conflict" and snapshot(path) == latest


def test_project_uses_only_complete_release_resources(project, monkeypatch):
    resources = skill_install._source_files()
    resources["references/private.md"] = b"notes for this workstation"
    resources[".env"] = b"local configuration"
    monkeypatch.setattr(skill_install, "_source_files", lambda: dict(resources))
    path = Path(skill_install.project_skill("install", project)["skill_dir"])
    before = snapshot(path)
    assert ".env" not in before and "references/private.md" not in before
    del resources["references/updates.md"]
    with pytest.raises(RemoteError) as error:
        skill_install.project_skill("install", project)
    assert error.value.code == "skill_source_invalid" and before == snapshot(path)


@pytest.mark.parametrize("change", ["modified", "missing", "extra", "manifest", "unowned", "personal"])
def test_project_never_replaces_unverified_files(project, change):
    if change == "personal":
        path = Path(skill_install.install_skill(project / ".claude")["skill_dir"])
    else:
        path = Path(skill_install.project_skill("install", project)["skill_dir"])
        assert skill_install.skill_status(project / ".claude")["integrity"] == "unknown"
        with pytest.raises(RemoteError):
            skill_install.install_skill(project / ".claude")
        with pytest.raises(RemoteError):
            skill_install.uninstall_skill(project / ".claude")
    if change == "modified":
        (path / "SKILL.md").write_bytes(b"hand edited")
    if change == "missing":
        (path / "scripts/rmg.sh").unlink()
    if change == "extra":
        (path / "USER.md").write_bytes(b"private instructions")
    if change == "manifest":
        manifest_path = path / skill_install.MANIFEST_NAME
        manifest = json.loads(manifest_path.read_bytes())
        manifest["bound_command"] = ["/unexpected"]
        manifest_path.write_bytes(skill_install._manifest_bytes(manifest))
    if change == "unowned":
        (path / skill_install.MANIFEST_NAME).unlink()
    before = snapshot(path)
    assert skill_install.project_skill("status", project)["integrity"] in {"unknown", "modified"}
    for action in ("install", "uninstall"):
        with pytest.raises(RemoteError) as error:
            skill_install.project_skill(action, project)
        assert error.value.code == "skill_conflict" and snapshot(path) == before


def test_project_refuses_profile_state_and_invalid_location(project, monkeypatch, capsys):
    for location in ("", project / "missing", Path(project.anchor)):
        with pytest.raises(RemoteError):
            skill_install.project_skill("install", location)
    for field in ("CLAUDE_CONFIG_DIR", "RMG_HOME", "RMG_INSTALL_ROOT"):
        with monkeypatch.context() as selected:
            selected.setenv(field, str(project / ".claude"))
            with pytest.raises(RemoteError):
                skill_install.project_skill("install", project)
    with monkeypatch.context() as selected:
        selected.setenv("CLAUDE_CONFIG_DIR", str(project / ".claude" / "skills"))
        with pytest.raises(RemoteError):
            skill_install.project_skill("install", project)
    assert cli.main(["--json", "skill", "install", "--project", str(project), "--claude-dir", "other"]) == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_arguments"
    assert not (project / ".claude").exists()


@pytest.mark.parametrize("override", [False, True])
def test_project_protects_running_standalone_even_without_its_environment(project, tmp_path, monkeypatch, override):
    root = tmp_path / "standalone"
    executable = root / "versions" / "0.10.0" / ("rmg.exe" if os.name == "nt" else "rmg")
    executable.parent.mkdir(parents=True)
    executable.touch()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))
    protected = [root, executable.parent]
    if override:
        other = tmp_path / "other install"
        other.mkdir()
        monkeypatch.setenv("RMG_INSTALL_ROOT", str(other))
        protected.append(other)
    else:
        monkeypatch.delenv("RMG_INSTALL_ROOT")
    for directory in protected:
        for action in ("status", "install", "uninstall"):
            with pytest.raises(RemoteError) as error:
                skill_install.project_skill(action, directory)
            assert error.value.code == "invalid_skill_path"
        assert not (directory / ".claude").exists()
    assert skill_install.project_skill("status", project)["integrity"] == "absent"


def test_project_rejects_linked_config(project, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    make_symlink(project / ".claude", outside, directory=True)
    with pytest.raises(RemoteError):
        skill_install.project_skill("install", project)
    assert not list(outside.iterdir())


def test_project_root_protects_user_profile_and_only_writes_one_claude_directory(project, tmp_path, monkeypatch):
    user = tmp_path / "user"
    bash_home = tmp_path / "Git Bash home"
    for directory in (user, bash_home):
        directory.mkdir()
    monkeypatch.setenv("USERPROFILE", str(user))
    monkeypatch.setenv("HOME", str(bash_home))
    for directory in {Path.home(), bash_home}:
        for action in ("status", "install", "uninstall"):
            with pytest.raises(RemoteError) as error:
                skill_install.project_skill(action, directory)
            assert error.value.code == "invalid_skill_path"
        assert not (directory / ".claude").exists()
    config = project / ".claude"
    config.mkdir()
    (config / "settings.json").write_bytes(b"{}")
    result = skill_install.project_skill("install", project)
    assert Path(result["skill_dir"]) == config / "skills" / "remote-mng"
    for directory in (config, config / "skills", Path(result["skill_dir"])):
        with pytest.raises(RemoteError) as error:
            skill_install.project_skill("install", directory)
        assert error.value.code == "invalid_skill_path"
        assert not (directory / ".claude").exists()
    assert (config / "settings.json").read_bytes() == b"{}"


@pytest.fixture
def invoke(project, monkeypatch):
    monkeypatch.setattr(skill_install, "__version__", "0.10.0")
    launcher = Path(skill_install.project_skill("install", project)["skill_dir"]) / "scripts/rmg.sh"
    bash = bash_executable()

    def run(*paths, override=None, args=("run", "qa", "business operation")):
        env = dict(os.environ, PATH=os.pathsep.join(map(str, paths)), PYTHONPATH="untrusted-modules",
                   HOME=str(project.parent), USERPROFILE=str(project.parent))
        env.pop("RMG_CLI", None)
        env.pop("LANG", None)
        env.pop("LC_ALL", None)
        if override is not None:
            env["RMG_CLI"] = str(override)
        return subprocess.run([bash, "--noprofile", "--norc", launcher.as_posix(), *args], env=env,
                              cwd=project, input="中文 stdin\n", capture_output=True, text=True, encoding="utf-8",
                              timeout=20)

    return run


def _probe(path, version="remote-mng 0.10.0"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n"
                    "if [ \"$1\" = --version ]; then\n"
                    "  printf '%s\\n' checked > \"$0.checked\"\n"
                    f"  printf '%s\\r\\n' '{version}'\n"
                    "  exit 0\nfi\n"
                    "printf 'arg=%s\\n' \"$@\"\n"
                    "printf 'msys=%s safe=%s path=%s\\n' \"$MSYS2_ARG_CONV_EXCL\" \"$PYTHONSAFEPATH\" \"$PYTHONPATH\"\n"
                    "while IFS= read -r line; do printf 'input=%s\\n' \"$line\"; done\nexit 7\n",
                    encoding="utf-8", newline="\n")
    path.chmod(0o755)
    return path


def test_project_wrapper_preserves_streams_and_arguments_and_override(invoke, tmp_path):
    cli_path = _probe(tmp_path / "user's bin" / "rmg")
    other = _probe(tmp_path / "different" / "rmg", "remote-mng 0.11.0")
    for result in (invoke(cli_path.parent), invoke(cli_path.parent, other.parent, override=cli_path),
                   invoke(cli_path.parent, override=other)):
        assert result.returncode == 7, result.stderr
        assert result.stdout.splitlines() == ["arg=run", "arg=qa", "arg=business operation",
                                              "msys=* safe=1 path=", "input=中文 stdin"]


def test_first_use_has_no_implicit_download_or_command_replay(invoke, tmp_path, monkeypatch, project):
    import test_skill_prepare as fixture

    cache = tmp_path / "member's programs"
    marker = tmp_path / "version.check"
    monkeypatch.setenv("RMG_SKILL_DOWNLOAD", "no-network")
    monkeypatch.setenv("RMG_SKILL_HOME", str(cache))
    monkeypatch.setenv("RMG_PREPARE_PROBE", marker.as_posix())
    monkeypatch.setattr(fixture, "VERSION", "0.10.0")
    archive, sha = fixture.artifact(tmp_path, reported="0.10.0", version="0.10.0")
    entry = project / ".claude/skills/remote-mng"
    before = snapshot(entry)
    result = invoke()
    assert result.returncode == 2 and "RMG_SKILL_NEEDS_CLI" in result.stderr and not cache.exists()
    assert invoke(args=("--prepare", "run", "qa", "echo")).returncode == 2 and not cache.exists()
    offline = ("--prepare", "--offline", str(archive), sha)
    monkeypatch.setenv("RMG_SKILL_HOME", str(project / "programs"))
    assert invoke(args=offline).returncode == 2 and not (project / "programs").exists()
    monkeypatch.setenv("RMG_SKILL_HOME", str(cache))
    for args in (offline, ("--prepare",), ("--version",)):
        result = invoke(args=args)
        assert result.returncode == 0 and result.stdout.strip() == "remote-mng 0.10.0", result.stderr
    assert snapshot(entry) == before
    executable = cache / "runtimes" / fixture.PLATFORM / "0.10.0" / fixture.EXE
    executable.write_bytes(executable.read_bytes() + b"\n")
    calls = marker.read_bytes()
    result = invoke(args=("--version",))
    assert result.returncode == 2 and "校验失败" in result.stderr and marker.read_bytes() == calls


@pytest.mark.parametrize("level", ["state", "platform", "version"])
def test_default_skill_state_rejects_links_into_project(invoke, project, tmp_path, monkeypatch, level):
    from test_skill_prepare import EXE, PLATFORM

    root = tmp_path / "member's cache"
    monkeypatch.setenv("RMG_SKILL_HOME", str(root))
    monkeypatch.delenv("RMG_HOME")
    runtime = root / "runtimes" / PLATFORM / "0.10.0"
    cli_path = _probe(runtime / EXE)
    (runtime / ".rmg-ready").write_text(hashlib.sha256(cli_path.read_bytes()).hexdigest(), encoding="ascii")
    state = root / "state" / PLATFORM / "0.10.0"
    link = {"state": state.parent.parent, "platform": state.parent, "version": state}[level]
    link.parent.mkdir(parents=True, exist_ok=True)
    dest = project / "tracked"
    dest.mkdir()
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(dest), str(link))
    else:
        link.symlink_to(dest, target_is_directory=True)
    try:
        result = invoke()
        assert result.returncode == 2 and "状态目录" in result.stderr
        assert not list(runtime.glob("*.checked"))
        monkeypatch.setenv("RMG_HOME", str(tmp_path / "explicit"))
        assert invoke().returncode == 7
        assert not list(dest.iterdir())
    finally:
        if os.name == "nt":
            link.rmdir()
        else:
            link.unlink()


def test_project_wrapper_no_lookup_fallback_or_checkout_execution(invoke, project, tmp_path):
    first = _probe(tmp_path / "first" / "rmg")
    second = _probe(tmp_path / "second" / "rmg")
    local = _probe(project / "rmg")
    launcher = project / ".claude/skills/remote-mng/scripts/rmg.sh"
    for result in (invoke(tmp_path / "missing"), invoke(first.parent, second.parent), invoke(project),
                   invoke(first.parent, override=launcher), invoke(first.parent, override="rmg"),
                   invoke(first.parent, override=tmp_path / "missing")):
        assert result.returncode == 2 and not result.stdout and "RMG_CLI" in result.stderr, result
    for path in (first, second, local):
        assert not path.with_suffix(".checked").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows Git Bash case aliases")
def test_project_wrapper_rejects_case_alias_of_checkout_before_version_probe(invoke, project):
    candidate = _probe(project / "tools" / "bin" / "rmg")
    alias = project.with_name(project.name.upper()) / "tools" / "bin"
    if not alias.is_dir():
        pytest.skip("Case-sensitive Windows directory")
    assert alias.samefile(candidate.parent)
    result = invoke(alias)
    assert result.returncode == 2 and "PATH 指向项目内" in result.stderr
    assert not candidate.with_suffix(".checked").exists()


@pytest.mark.parametrize("version", ["another-program 1.0.0", "remote-mng 0.9.99", "remote-mng 0.10.0-rc1"])
def test_project_wrapper_rejects_incompatible_cli_before_sending_business_arguments(invoke, tmp_path, version):
    entry = _probe(tmp_path / "member" / "rmg", version)
    result = invoke(entry.parent)
    assert result.returncode == 2 and not result.stdout and "0.10.0" in result.stderr
    assert "business operation" not in result.stderr and entry.with_suffix(".checked").exists()


def test_project_wrapper_runs_actual_local_cli_and_preserves_cwd(invoke):
    binary = Path(sys.executable).parent / ("rmg.exe" if os.name == "nt" else "rmg")
    assert binary.is_file()
    result = invoke(binary.parent, args=("--json", "skill", "status", "--project", "."))
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["integrity"] == "verified"


@pytest.mark.skipif(os.name != "nt", reason="Git Bash PATH for the Windows installer")
def test_project_wrapper_finds_git_bash_launcher_and_preserves_home(invoke, tmp_path, monkeypatch):
    root = tmp_path / "windows program"
    home = tmp_path / "user's state"
    launcher = _probe(root / "bin/rmg")
    # The stable shell launcher receives the personal management home before flags.
    launcher.write_text(launcher.read_text(encoding="utf-8").replace('$1', '$3'), newline="\n", encoding="utf-8")
    (root / ".remote-mng-install.json").write_text(json.dumps({"home": str(home)}), encoding="utf-8")
    monkeypatch.setattr(command_install, "_windows_path", lambda *_: {"state": "isolated"})
    assert command_install.install_command(root)["state"] == "isolated"
    result = invoke(root / "commands")
    assert result.returncode == 7, result.stderr
    assert result.stdout.splitlines()[:3] == ["arg=--home", "arg=" + str(home), "arg=run"]
    (root / "commands/rmg.sh").unlink()
    result = invoke(root / "commands")
    assert result.returncode == 2 and "commands/rmg.sh" in result.stderr
    assert "RMG_SKILL_NEEDS_CLI" in result.stderr

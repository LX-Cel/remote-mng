"""CLI discovery tests use a private profile and never change the real PATH."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
from types import SimpleNamespace

import pytest

from remote_mng import command_install as command
from remote_mng.errors import RemoteError


@pytest.fixture
def personal(tmp_path, monkeypatch):
    profile = tmp_path / "user's 中文 profile"
    profile.mkdir()
    monkeypatch.setenv("HOME", str(profile))
    monkeypatch.setenv("USERPROFILE", str(profile))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(profile / ".config"))
    monkeypatch.delenv("ZDOTDIR", raising=False)
    return profile


@pytest.fixture
def installation(tmp_path):
    root = tmp_path / "program's 中文 dir"
    root.mkdir()
    home = tmp_path / "state's 中文 data"
    (root / ".remote-mng-install.json").write_text(json.dumps({"home": str(home)}), encoding="utf-8")
    return root, home


def test_posix_shell_profiles_keep_existing_bytes_and_only_one_path_block(personal):
    prior = b"# personal aliases\nexport USER_SETTING=yes\n"
    bash = personal / ".bashrc"
    bash.write_bytes(prior)
    bash.chmod(0o600)
    login = personal / ".bash_profile"
    login.write_bytes(b"# custom login file\n")
    records = {}
    first = command._posix_path(personal / "app's commands", personal, records)
    assert first["state"] == "ready" and first["path_updated"]
    assert bash.read_bytes().startswith(prior)
    assert login.read_text(encoding="utf-8").startswith("# custom login file\n")
    snapshot = {path: Path(path).read_bytes() for path in first["shell_files"]}
    second = command._posix_path(personal / "app's commands", personal, records)
    assert second["path_updated"] is False
    assert snapshot == {path: Path(path).read_bytes() for path in snapshot}
    assert len(records) == 6  # profile, bashrc, zprofile, zshrc, existing bash_profile, fish


def test_posix_conflicting_or_modified_profile_block_is_preserved(personal):
    path = personal / ".bashrc"
    path.write_text(command._BEGIN + "\nexport PATH=mine\n" + command._END + "\n", encoding="utf-8")
    original = path.read_bytes()
    with pytest.raises(RemoteError, match="customized"):
        command._posix_path(personal / "commands", personal, {})
    assert path.read_bytes() == original
    assert not (personal / ".profile").exists()  # Validate every file before writing any.


def test_posix_existing_symlink_profile_is_preserved(personal, tmp_path):
    target = tmp_path / "original-profile"
    target.write_bytes(b"keep me")
    try:
        (personal / ".profile").symlink_to(target)
    except OSError:
        pytest.skip("Creating a symlink requires platform privileges")
    with pytest.raises(RemoteError):
        command._posix_path(personal / "commands", personal, {})
    assert target.read_bytes() == b"keep me"


def fake_registry(monkeypatch, *, value=r"C:\Existing;%PERSONAL_BIN%", kind=2):
    registry = SimpleNamespace(value=value, kind=kind, calls=[], HKEY_CURRENT_USER="HKCU",
                               KEY_QUERY_VALUE=1, KEY_SET_VALUE=2, REG_SZ=1, REG_EXPAND_SZ=2)

    class Key:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    def create(*args):
        registry.calls.append(("open", args))
        return Key()

    def write(key, name, reserved, write_kind, text):
        registry.calls.append(("write", text))
        registry.value, registry.kind = text, write_kind

    registry.CreateKeyEx = create
    registry.QueryValueEx = lambda *args: (registry.value, registry.kind)
    registry.SetValueEx = write
    monkeypatch.setitem(sys.modules, "winreg", registry)
    monkeypatch.setattr(command, "_notify_windows_environment", lambda: None)
    return registry


def test_windows_user_path_preserves_existing_entries_and_registry_type(personal, monkeypatch):
    registry = fake_registry(monkeypatch)
    monkeypatch.setattr(command, "_windows_profile", lambda: personal)
    directory = personal / "commands"
    first = command._windows_path(directory, personal)
    assert first["state"] == "ready" and first["path_updated"]
    assert registry.value == str(directory) + r";C:\Existing;%PERSONAL_BIN%"
    assert registry.kind == 2
    second = command._windows_path(directory, personal)
    assert second["path_updated"] is False
    assert len([call for call in registry.calls if call[0] == "write"]) == 1


def test_windows_redirected_profile_never_opens_real_registry(personal, monkeypatch):
    registry = fake_registry(monkeypatch)
    monkeypatch.setattr(command, "_windows_profile", lambda: personal.parent / "real-user")
    result = command._windows_path(personal / "commands", personal)
    assert result["state"] == "isolated"
    assert not result["path_updated"] and registry.calls == []


def test_install_repeats_and_preserves_custom_command(personal, installation, monkeypatch):
    root, home = installation
    if os.name == "nt":
        monkeypatch.setattr(command, "_windows_path", lambda *args: {"state": "ready", "path_updated": False})
    result = command.install_command(root)
    assert result["state"] == "ready"
    name = "rmg.cmd" if os.name == "nt" else "rmg"
    alias = "remote-mng.cmd" if os.name == "nt" else "remote-mng"
    assert (root / "commands" / alias).is_file()
    assert command.install_command(root)["state"] == "ready"
    wrapper = root / "commands" / name
    wrapper.write_bytes(b"my custom wrapper")
    result = command.install_command(root)
    assert result["state"] == "attention"
    assert result["error_code"] == "command_integration_conflict"
    assert wrapper.read_bytes() == b"my custom wrapper"


@pytest.mark.skipif(os.name != "nt", reason="Windows command pointer newline regression")
@pytest.mark.parametrize("pointer,valid", [(b"0.9.3\n", True), (b"0.9.3\r\n", True), (b"0.9.3", True), (b"bad-pointer\n", False)])
def test_windows_command_validates_production_lf_pointer(personal, installation, monkeypatch, pointer, valid):
    root, _ = installation
    monkeypatch.setattr(command, "_windows_path", lambda *args: {"state": "ready", "path_updated": False})
    assert command.install_command(root)["state"] == "ready"
    (root / "current-version").write_bytes(pointer)
    result = subprocess.run([os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", "rmg --version"],
                            cwd=root / "commands", capture_output=True, timeout=15)
    # There is deliberately no executable fixture: a valid pointer advances to
    # executable-path lookup (3), while malformed values stop at validation (2).
    assert result.returncode == (3 if valid else 2), result.stderr


@pytest.mark.parametrize("change", [None, "unfrozen", "missing_marker", "fresh_marker", "home", "binding", "executable", "pointer", "owner"])
def test_upgrade_setup_only_integrates_its_verified_owned_frozen_install(tmp_path, personal, monkeypatch, change):
    from remote_mng import __version__, distribution as dist
    from test_distribution import artifact
    root, home = tmp_path / "installed", tmp_path / "state"
    root.mkdir()
    archive, checksum = artifact(tmp_path, version=__version__)
    directory = root / "versions" / __version__
    directory.mkdir(parents=True)
    manifest = dist._extract(archive, checksum, directory)
    (root / "bin").mkdir()
    launcher = root / "bin/rmg"
    launcher.write_text("owned launcher", encoding="utf-8")
    dist._pointer(root, __version__)
    marker = root / ".remote-mng-install.json"
    dist._json(marker, {"format": 1, "managed_by": dist.OWNER, "home": str(home)})
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(directory / manifest["executable"]))
    calls = []
    monkeypatch.setattr(command, "install_command", lambda path: calls.append(path) or {"state": "ready"})
    binding = [str(launcher)] if os.name == "nt" else ["/bin/sh", str(launcher)]
    if change == "unfrozen":
        monkeypatch.delattr(sys, "frozen")
    elif change == "missing_marker":
        marker.unlink()
    elif change == "fresh_marker":
        dist._json(marker, {"format": 1, "managed_by": dist.OWNER, "previous_version": None})
    elif change == "home":
        home = tmp_path / "another-home"
    elif change == "binding":
        binding = [str(directory / manifest["executable"])]
    elif change == "executable":
        monkeypatch.setattr(sys, "executable", str(tmp_path / manifest["executable"]))
    elif change == "pointer":
        dist._pointer(root, "0.0.1")
    elif change == "owner":
        dist._json(marker, {"format": 1, "managed_by": "someone else", "home": str(home)})
    result = dist._integrate_bound_command(home, binding)
    assert calls == ([root] if change is None else [])
    assert result == ({"state": "ready"} if change is None else None)


@pytest.mark.skipif(os.name == "nt", reason="Execute a real POSIX login-shell PATH block")
def test_new_shell_finds_command_and_home_can_be_overridden(personal, installation):
    root, home = installation
    (root / "bin").mkdir()
    (root / "bin/rmg").write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n", encoding="utf-8")
    assert command.install_command(root)["state"] == "ready"
    env = {**os.environ, "PATH": "/usr/bin:/bin", "HOME": str(personal)}
    script = f". {shlex.quote(str(personal / '.profile'))}; rmg ui; remote-mng --home /tmp/explicit ui"
    output = subprocess.run(["/bin/sh", "-c", script], env=env, capture_output=True, text=True, check=True).stdout.splitlines()
    assert output == ["--home", str(home), "ui", "--home", str(home), "--home", "/tmp/explicit", "ui"]

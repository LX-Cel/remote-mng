"""Update targeting must not adopt a different installation on the same machine."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
from types import SimpleNamespace

import pytest

from remote_mng import __version__, config, distribution as dist, installer, source_updates, updates
from remote_mng.diagnostics import local_doctor
from remote_mng.errors import RemoteError
from remote_mng.runtime import CONTRACTS, platform_tag


@pytest.mark.parametrize(("home", "environment", "selected"), [
    (None, None, "profile/.remote-mng"),
    ("", "", "profile/.remote-mng"),
    (None, "environment-state", "environment-state"),
    (Path("explicit-state"), "environment-state", "explicit-state"),
])
async def test_management_home_precedence_and_no_writes_until_open(tmp_path, monkeypatch, home, environment, selected):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "profile"))
    if environment is None:
        monkeypatch.delenv("RMG_HOME", raising=False)
    else:
        monkeypatch.setenv("RMG_HOME", environment)
    claude = tmp_path / "claude"
    expected = tmp_path / selected
    assert updates._context(home, claude_dir=claude)[0] == expected
    assert await dist._precheck(home, claude) == expected
    assert (await local_doctor(home, claude))["home"] == str(expected)
    config.ensure_config_compatible(home, "0.8.0")
    assert not list(tmp_path.iterdir())

    assert config.home_path(home) == expected
    assert expected.is_dir() and not (expected / "config.json").exists()
    assert not (expected / "runtime").exists()


async def test_management_home_normalization_keeps_update_and_diagnostic_rules(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RMG_HOME", "intermediate/../state")
    (tmp_path / "intermediate").mkdir()
    lexical = tmp_path / "intermediate/../state"
    physical = tmp_path / "state"
    claude = tmp_path / "claude"
    assert lexical != physical
    assert updates._context(claude_dir=claude)[0] == lexical
    assert await dist._precheck(None, claude) == lexical
    assert (await local_doctor(claude_dir=claude))["home"] == str(physical)
    assert not physical.exists()
    assert config.home_path() == physical


def test_generated_launchers_keep_literal_tilde_in_selected_state_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "install"
    root.mkdir()
    monkeypatch.setenv("RMG_HOME", "~/state")
    dist._launchers(root)
    script = (root / "bin/open-console.sh").read_text(encoding="utf-8")
    assert f"--home {shlex.quote(str(tmp_path / '~/state'))} ui" in script
    assert not (tmp_path / "~").exists()


@pytest.fixture
def neighboring_installation(tmp_path, monkeypatch):
    """A real owned standalone marker beside a separate Python installation."""
    personal = tmp_path / "personal"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: personal))
    monkeypatch.setenv("LOCALAPPDATA", str(personal / "Local"))
    home, claude = tmp_path / "source-state", tmp_path / "source-Claude"
    monkeypatch.setenv("RMG_HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    monkeypatch.setattr(updates.sys, "frozen", False, raising=False)
    prefix = tmp_path / "uv-tools/remote-mng"
    prefix.mkdir(parents=True)
    monkeypatch.setattr(updates.sys, "prefix", str(prefix))
    monkeypatch.setattr(updates.sys, "executable", str(prefix / "bin/python"))
    root = dist._root()
    version = root / "versions/0.8.0"
    version.mkdir(parents=True)
    executable = "rmg.exe" if os.name == "nt" else "rmg"
    (version / executable).write_bytes(b"neighboring standalone fixture")
    dist._json(version / dist.MANIFEST, {
        "format": 1, "product": "remote-mng", "version": "0.8.0",
        "platform": platform_tag(), "executable": executable, "contracts": CONTRACTS,
        "files": {executable: hashlib.sha256((version / executable).read_bytes()).hexdigest()},
    })
    dist._json(root / ".remote-mng-install.json", {
        "format": 1, "managed_by": dist.OWNER, "home": str(tmp_path / "standalone-state"),
        "claude_dir": str(tmp_path / "standalone-Claude"),
    })
    (root / "current-version").write_text("0.8.0\n", encoding="ascii")
    assert dist.installation_status(root)["installed"]
    original = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    return SimpleNamespace(home=home, claude=claude, prefix=prefix, root=root,
                           executable=version / executable, original=original,
                           owned_home=tmp_path / "standalone-state", owned_claude=tmp_path / "standalone-Claude")


def identify_python(monkeypatch, context, kind):
    direct = {"url": "file:///isolated/source", "dir_info": {"editable": True}} if kind == "source_checkout" else {}
    monkeypatch.setattr(updates.metadata, "distribution", lambda name: SimpleNamespace(
        read_text=lambda filename: json.dumps(direct)))
    if kind == "uv_tool":
        (context.prefix / "uv-receipt.toml").write_text("# isolated detection fixture", encoding="utf-8")
        # uv ownership/receipt validation has its own real-environment suite.
        # This regression exercises context, status, plan and dispatch targeting.
        monkeypatch.setattr(source_updates, "describe_installation", lambda: {
            "kind": "uv_tool", "source_updatable": True, "prefix": str(context.prefix),
            "python": updates.sys.executable, "version": __version__, "blockers": [],
        })


@pytest.mark.parametrize("kind", ["source_checkout", "uv_tool", "python_environment"])
@pytest.mark.parametrize("explicit_context", [False, True])
async def test_source_status_check_and_start_ignore_default_standalone(
    neighboring_installation, monkeypatch, kind, explicit_context,
):
    context = neighboring_installation
    identify_python(monkeypatch, context, kind)
    selected = {"home": context.home, "claude_dir": context.claude} if explicit_context else {}
    release = {"repository": "owner/repo", "tag": "v9.0.0", "version": "9.0.0",
               "asset": "bundle.zip", "sha256": "a" * 64,
               "wheel": {"asset": "remote_mng-9.0.0-py3-none-any.whl", "sha256": "b" * 64}}
    monkeypatch.setattr(updates, "_release", lambda *args: release)
    spawned = []

    def stop_before_spawn(command, home, update_id):
        spawned.append(updates._read(updates._directory(home) / f"update-{update_id}.json"))
        raise RemoteError("isolated_test_stop", "Do not start a real worker in this targeting regression")

    monkeypatch.setattr(updates, "_spawn", stop_before_spawn)
    status = await updates.update_status(**selected)
    assert status["installation"]["kind"] == kind
    assert status["installation"]["current_version"] == __version__
    assert status["installation"]["install_dir"] == str(context.prefix)
    assert status["components"]["skill"]["installed"] is False
    assert status["network_checked"] is False
    plan = await updates.check_update(**selected)
    assert plan["installation"]["kind"] == kind
    assert plan["home"] == str(context.home)
    assert plan["claude_dir"] == str(context.claude)
    assert plan["install_dir"] == str(context.prefix)
    with pytest.raises(RemoteError) as caught:
        await updates.start_update(**selected, plan_id=plan["id"])
    if kind == "uv_tool":
        assert caught.value.code == "isolated_test_stop"
        assert len(spawned) == 1 and spawned[0]["plan"] == plan
        assert spawned[0]["installation"]["kind"] == "uv_tool"
    else:
        assert caught.value.code == "update_blocked"
        assert any(item["code"] == "source_installation" for item in caught.value.details["blockers"])
        assert spawned == []
    assert context.original == {path: path.read_bytes() for path in context.root.rglob("*") if path.is_file()}
    assert not context.owned_home.exists() and not context.owned_claude.exists()


def test_explicit_standalone_root_keeps_owned_context_and_direct_overrides(neighboring_installation):
    context = neighboring_installation
    assert updates._context(install_dir=context.root) == (context.owned_home, context.root, context.owned_claude)
    assert updates._context(context.home, context.root, context.claude) == (context.home, context.root, context.claude)
    assert updates._installation(context.root)["kind"] == "standalone"


def test_installed_frozen_cli_uses_its_root_without_source_fallback(neighboring_installation, monkeypatch):
    context = neighboring_installation
    custom_root = context.root.parent / "custom-installation"
    shutil.copytree(context.root, custom_root)
    monkeypatch.setattr(updates.sys, "frozen", True)
    monkeypatch.setattr(updates.sys, "executable", str(custom_root / context.executable.relative_to(context.root)))
    assert updates._context() == (context.owned_home, custom_root, context.owned_claude)
    assert updates._context(context.home, claude_dir=context.claude) == (context.home, custom_root, context.claude)


def test_source_installer_still_deliberately_selects_default_standalone(neighboring_installation):
    context = neighboring_installation
    assert installer._context(None, None, None) == (context.owned_home, context.root, context.owned_claude)
    assert installer._context(context.home, None, context.claude) == (context.home, context.root, context.claude)


def test_first_source_installer_uses_empty_default_root(neighboring_installation, monkeypatch, tmp_path):
    context = neighboring_installation
    personal = tmp_path / "new-personal"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: personal))
    monkeypatch.setenv("LOCALAPPDATA", str(personal / "Local"))
    root = dist._root()
    assert not root.exists()
    assert installer._context(None, None, None) == (context.home, root, context.claude)
    assert root != context.prefix and not root.exists()


async def test_source_console_rejects_old_default_standalone_plan(neighboring_installation, monkeypatch):
    context = neighboring_installation
    identify_python(monkeypatch, context, "source_checkout")
    directory = updates._directory(context.home, create=True)
    plan_id = "1" * 32
    dist._json(directory / f"plan-{plan_id}.json", {
        "id": plan_id, "home": str(context.home), "install_dir": str(context.root),
        "claude_dir": str(context.owned_claude), "action": "update", "state": "ready",
    })
    monkeypatch.setattr(updates, "_spawn", lambda *args, **kwargs: pytest.fail("An unrelated plan must not start"))
    # The source dashboard passes only its own home, like this call.
    status = await updates.update_status(home=context.home)
    assert status["installation"]["kind"] == "source_checkout"
    with pytest.raises(RemoteError) as caught:
        await updates.start_update(home=context.home, plan_id=plan_id)
    assert caught.value.code == "invalid_update_plan"
    assert context.original == {path: path.read_bytes() for path in context.root.rglob("*") if path.is_file()}


def test_corrupt_unrelated_marker_cannot_break_source_context(neighboring_installation, monkeypatch):
    context = neighboring_installation
    (context.root / ".remote-mng-install.json").write_text("not JSON", encoding="utf-8")
    identify_python(monkeypatch, context, "source_checkout")
    home, root, claude = updates._context()
    assert (home, root, claude) == (context.home, context.prefix, context.claude)
    assert updates._installation(root)["kind"] == "source_checkout"

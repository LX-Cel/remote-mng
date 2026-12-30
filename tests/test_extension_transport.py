"""Real SSH and SFTP through an explicitly approved transport provider."""
from pathlib import Path

import pytest

from remote_mng.core import Manager
from remote_mng.errors import RemoteError
from remote_mng.extensions.packages import build
from remote_mng.extensions.registry import Registry
from remote_mng.extensions.scaffold import init
from remote_mng import transports
from test_transports import ssh_target  # noqa: F401


async def test_relay_keeps_host_identity_files_and_control(tmp_path, ssh_target):  # noqa: F811
    cfg, remote = ssh_target
    manager = Manager(tmp_path / "home")
    registry = Registry(manager.config.home)
    folder = tmp_path / "tunnel"
    try:
        init(folder, "python", template="transport")
        info = build(folder)
        registry.install(info["path"], info["sha256"], ["transport.open"])
        cfg = {**cfg, "transport": {"action": "tunnel.connect", "sha256": info["sha256"]}}
        manager.config.put("lab", cfg)
        target = manager.connection_target("lab", "exec")
        result = await transports.run_command(target, "check-result")
        assert result["exit_code"] == 7 and "output" in result["stdout"]
        (remote / "report.txt").write_text("ok")
        files = await manager.dispatch("file.list", {"target": "lab"})
        assert "report.txt" in str(files)
        # Traffic to the original address is possible, so a silent direct fallback would pass.
        registry.change("tunnel", "disable")
        with pytest.raises(RemoteError) as exc:
            await transports.run_command(target, "check-result")
        assert exc.value.code == "extension_disabled"
        registry.change("tunnel", "enable")
        with pytest.raises(RemoteError) as exc:
            await manager.dispatch("extension.run", {"action": "tunnel.connect", "request_id": "bypass",
                                                      "sha256": info["sha256"]})
        assert exc.value.code == "extension_permission"
        # A key trusted only for localhost must not authorize a different hostname over a relay.
        entry = folder / "main.py"
        entry.write_text(entry.read_text().replace('route["host"]', '"127.0.0.1"'))
        other = build(folder)
        registry.install(other["path"], other["sha256"], ["transport.open"])
        with pytest.raises(RemoteError) as exc:
            await transports.run_command(target, "check-result")
        assert exc.value.code == "extension_changed"
        cfg["transport"]["sha256"] = other["sha256"]
        manager.config.put("new", {**cfg, "host": "other.invalid"})
        assert Path(cfg["known_hosts"]).is_file()
        with pytest.raises(RemoteError) as exc:
            await transports.run_command(manager.connection_target("new", "exec"), "check-result")
        assert exc.value.code == "host_key_untrusted"
    finally:
        await manager.close()


@pytest.fixture
def saved_route(tmp_path):
    from remote_mng.config import Config

    home = tmp_path / "user"
    Config(home).put("board", {"host": "localhost",
                              "transport": {"action": "tunnel.connect", "sha256": "a" * 64}})
    return home


@pytest.mark.parametrize("kind", ["standalone", "uv_tool"])
async def test_route_stops_legacy_rollback_before_dispatch(saved_route, monkeypatch, kind):
    from remote_mng import updates

    config = saved_route / "config.json"
    original = config.read_bytes()
    target = "0.42.1"
    monkeypatch.setattr(updates, "_installation", lambda _: {
        "kind": kind, "current_version": "0.43.0", "versions": [target, "0.43.0"], "previous_version": target})
    monkeypatch.setattr(updates, "_spawn", lambda *args: pytest.fail("worker should not launch"))
    with pytest.raises(RemoteError) as blocked:
        await updates.start_update(saved_route, install_dir=saved_route.parent / "install", rollback=True)
    assert blocked.value.code == "config_version_incompatible"
    assert blocked.value.details["configuration_changed"] is False
    assert "tunnel.connect" not in str(blocked.value.as_dict())
    assert config.read_bytes() == original


async def test_route_preflight_and_activation_use_the_candidate_core(saved_route, tmp_path, monkeypatch):
    from remote_mng import distribution as dist

    root = tmp_path / "install"
    original = (saved_route / "config.json").read_bytes()
    legacy = {"version": "0.42.1", "platform": dist.platform_tag()}
    monkeypatch.setattr(dist, "installation_status", lambda _: {"previous_version": legacy["version"]})
    monkeypatch.setattr(dist, "_manifest", lambda _: legacy)
    monkeypatch.setattr(dist, "_verify", lambda *args: pytest.fail("probe must not start"))
    with pytest.raises(RemoteError) as rejected:
        await dist._prepare_rollback_locked(root, saved_route, None)
    assert rejected.value.code == "config_version_incompatible"
    with pytest.raises(RemoteError) as blocked:
        await dist._activate(root, root, legacy, saved_route, tmp_path / "claude", {})
    assert blocked.value.code == "config_version_incompatible"
    assert not root.exists()
    assert (saved_route / "config.json").read_bytes() == original


def test_routes_follow_extension_api_not_the_distribution_number(saved_route):
    from remote_mng.config import ensure_config_compatible

    ensure_config_compatible(saved_route, "0.43.0")
    ensure_config_compatible(saved_route, "0.42.1", extension_api=1)
    for api in (None, False, True, 0, "1"):
        with pytest.raises(RemoteError, match="SSH"):
            ensure_config_compatible(saved_route, "0.42.1", extension_api=api)


def test_rollback_uses_the_embedded_core_even_when_versions_are_reversed(saved_route):
    from remote_mng import distribution as dist

    candidate = {"distribution": {"core": {"version": "0.42.1"}}}
    with pytest.raises(RemoteError, match="SSH"):
        dist._check_configuration(saved_route, candidate, "5.0.0")
    dist._check_configuration(saved_route, {**candidate, "extension_api": 1}, "0.1.0")
    dist._check_configuration(saved_route, {"distribution": {"core": {"version": "0.43.0"}}}, "0.1.0")


def test_plain_devices_keep_legacy_rollback(tmp_path):
    from remote_mng.config import Config, ensure_config_compatible

    home = tmp_path / "user"
    Config(home).put("board", {"host": "localhost"})
    ensure_config_compatible(home, "0.42.1")
    (home / "config.json").write_text('{"targets":{"board":{"transport":null}}}', encoding="utf-8")
    with pytest.raises(RemoteError, match="SSH"):
        ensure_config_compatible(home, "0.42.1")

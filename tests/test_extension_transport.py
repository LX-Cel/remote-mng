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

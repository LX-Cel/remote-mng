"""Successful standalone updates integrate commands after verification only."""
# ruff: noqa: F811 -- pytest injects the imported journey fixture.
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from remote_mng import command_install
from remote_mng import updates as upd
from remote_mng.errors import RemoteError
from test_updates import checked_record, journey  # noqa: F401


@pytest.fixture
def command_calls(journey, monkeypatch):
    home, root, _, state = journey
    # A private marker lets tests also cover integrations that require an
    # installed standalone root. No real home, PATH, profile or HKCU is used.
    upd.dist._json(root / ".remote-mng-install.json", {"home": str(home)})
    calls = []

    def integrate(selected):
        calls.append(Path(selected))
        assert state["running"]
        assert not state["maintenance"]
        assert ("verify", state["version"]) in state["calls"]
        return {"state": "ready", "command": "rmg ui", "path_updated": True}

    monkeypatch.setattr(command_install, "install_command", integrate)
    return calls


@pytest.mark.parametrize("action,version,final", [
    ("update", "0.4.0", "succeeded"), ("rollback", "0.2.0", "rolled_back"),
])
async def test_verified_update_and_rollback_integrate_installed_commands(journey, command_calls, action, version, final):
    home, root, _, state = journey
    record = await checked_record(journey)
    record["plan"].update(action=action, target_version=version)
    await upd._execute(home, record)
    assert command_calls == [root]
    assert record["state"] == final and state["version"] == version
    assert record["command_integration"]["state"] == "ready"
    persisted = upd._read(upd._directory(home) / ("update-" + record["id"] + ".json"))
    assert persisted["command_integration"] == record["command_integration"]


async def test_command_setup_attention_does_not_rollback_verified_update(journey, monkeypatch):
    home, root, _, state = journey
    calls = []
    attention = {"state": "attention", "error_code": "command_integration_conflict",
                 "fallback": str(root / "bin/open-console.sh"), "path_updated": False}
    monkeypatch.setattr(command_install, "install_command", lambda selected: calls.append(Path(selected)) or attention)
    record = await checked_record(journey)
    await upd._execute(home, record)
    assert calls == [root]
    assert record["state"] == "succeeded"
    assert record["command_integration"] == attention
    assert state["version"] == "0.4.0" and "recovery" not in record


async def test_failed_preflight_never_integrates_commands(journey, command_calls, monkeypatch):
    home, _, _, _ = journey
    record = await checked_record(journey)
    monkeypatch.setattr(upd, "_preflight_process", AsyncMock(side_effect=RemoteError("update_blocked", "fixture refusal")))
    with pytest.raises(RemoteError):
        await upd._execute(home, record)
    assert not command_calls
    assert "command_integration" not in record


async def test_failed_new_version_verification_restores_old_without_changing_commands(journey, command_calls, monkeypatch):
    home, _, _, state = journey
    record = await checked_record(journey)

    async def verify(home, root, claude, version, restart):
        if version == "0.4.0":
            raise RemoteError("update_verification_failed", "fixture candidate refused")
        return {"state": "ready"}

    monkeypatch.setattr(upd, "_verify_live", verify)
    with pytest.raises(RemoteError):
        await upd._execute(home, record)
    assert not command_calls and "command_integration" not in record
    assert state["version"] == "0.3.0" and record["recovery"]["state"] == "restored"

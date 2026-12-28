"""Only a slow health probe can be repeated. A business RPC never can."""

import asyncio
import os
import subprocess
import sys

import pytest

from remote_mng.client import Client
from remote_mng.config import atomic_json
from remote_mng.errors import RemoteError


@pytest.fixture(params=[False, True], ids=["agent", "cli"])
def local_client(request, tmp_path, monkeypatch):
    client = Client(tmp_path, autostart=False)
    client.short_lived = request.param
    atomic_json(client.info_path, {"port": 12345, "pid": os.getpid(), "token": "synthetic"})

    def unexpected_start(*args, **kwargs):
        pytest.fail("A slow ping must not launch another manager")

    monkeypatch.setattr("remote_mng.client.subprocess.Popen", unexpected_start)
    return client


def intercept(client, monkeypatch, send):
    monkeypatch.setattr(client, "_post" if client.short_lived else "_async_post", send)


@pytest.mark.parametrize("lost_reply", [False, True])
async def test_slow_probe_can_recover_but_input_is_never_repeated(local_client, monkeypatch, lost_reply):
    calls = []

    async def send(info, body, timeout):
        calls.append(body["method"])
        if len(calls) == 1:
            raise TimeoutError
        if body["method"] == "session.write":
            assert body["params"]["request_id"] == "one-submission"
            if lost_reply:
                raise TimeoutError
        return {"ok": True, "result": {"written": True}}

    intercept(local_client, monkeypatch, send)
    submission = local_client.call("session.write", {"request_id": "one-submission"})
    if lost_reply:
        with pytest.raises(RemoteError) as exc:
            await submission
        assert exc.value.code == "daemon_unreachable"
        assert exc.value.details["outcome"] == "unknown"
    else:
        assert (await submission)["written"]
    assert calls == ["server.ping", "server.ping", "session.write"]


@pytest.mark.parametrize("autostart", [True, False])
async def test_stalled_manager_is_not_a_missing_installation(local_client, monkeypatch, autostart):
    local_client.autostart = autostart
    calls = []

    async def stalled(info, body, timeout):
        calls.append(body["method"])
        raise TimeoutError

    intercept(local_client, monkeypatch, stalled)
    with pytest.raises(RemoteError) as exc:
        await local_client.call("target.list")
    assert calls == ["server.ping", "server.ping"]
    assert exc.value.code == "daemon_unreachable"
    assert exc.value.details["stage"] == "health_check"
    assert "business_input" not in exc.value.details


@pytest.mark.parametrize("change", ["replacement", "update"])
@pytest.mark.parametrize("during", [1, 2])
async def test_slow_check_stays_on_the_original_manager(local_client, monkeypatch, change, during):
    calls = []
    monkeypatch.delenv("RMG_UPDATE_ID", raising=False)

    async def change_owner(info, body, timeout):
        calls.append(body["method"])
        if len(calls) == during:
            if change == "replacement":
                atomic_json(local_client.info_path, {**info, "pid": info["pid"] + 1})
            else:
                atomic_json(local_client.runtime / "update-switch.json", {"id": "isolated-test"})
        if len(calls) == 1:
            raise TimeoutError
        return {"ok": True, "result": {"running": True}}

    intercept(local_client, monkeypatch, change_owner)
    with pytest.raises(RemoteError) as exc:
        await local_client.call("session.write", {"request_id": "stay-local"})
    assert calls == ["server.ping"] * during
    assert exc.value.code == ("daemon_unreachable" if change == "replacement" else "update_in_progress")


@pytest.mark.parametrize("problem", [ConnectionRefusedError, asyncio.CancelledError])
async def test_declined_or_cancelled_health_probe_is_not_retried(local_client, monkeypatch, problem):
    calls = []

    async def stopped(info, body, timeout):
        calls.append(body["method"])
        raise problem

    intercept(local_client, monkeypatch, stopped)
    if problem is ConnectionRefusedError:
        with pytest.raises(RemoteError) as exc:
            await local_client.ensure()
        assert exc.value.code == "daemon_not_running"
    else:
        with pytest.raises(asyncio.CancelledError):
            await local_client.ensure()
    assert calls == ["server.ping"]


@pytest.mark.skipif(os.name != "nt", reason="Winsock may time out before reporting connection refusal")
async def test_dead_owner_registration_does_not_block_startup(tmp_path, monkeypatch):
    owner = subprocess.Popen([sys.executable, "-I", "-c", "pass"])
    assert owner.wait(10) == 0
    client = Client(tmp_path, autostart=False)
    atomic_json(client.info_path, {"port": 12345, "pid": owner.pid, "token": "synthetic"})
    calls = []

    async def timed_out(info, body, timeout):
        calls.append(body["method"])
        raise TimeoutError

    intercept(client, monkeypatch, timed_out)
    with pytest.raises(RemoteError) as exc:
        await client.ensure()
    assert exc.value.code == "daemon_not_running"
    assert calls == ["server.ping"]

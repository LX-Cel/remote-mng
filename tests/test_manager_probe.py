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


@pytest.mark.parametrize("command", ["agent", "cli", "update"])
async def test_cold_start_waits_for_registration_and_sends_business_input_once(tmp_path, monkeypatch, command):
    """A cold native manager can publish its first registration after the old 20 s deadline."""
    from types import SimpleNamespace
    from remote_mng import updates

    client = Client(tmp_path)
    client.short_lived = command == "cli"
    loop = asyncio.get_running_loop()
    started = loop.time()
    elapsed = 0
    calls = []
    launches = []

    def spawn(*args, **kwargs):
        launches.append(True)
        return SimpleNamespace(poll=lambda: None)

    async def tick(seconds):
        nonlocal elapsed
        elapsed += seconds
        if elapsed >= 25 and not client.info_path.exists():
            atomic_json(client.info_path, {"port": 12345, "token": "synthetic", "pid": os.getpid()})

    async def send(info, body, timeout):
        calls.append(body["method"])
        return {"ok": True, "result": {"version": "1.0.0"}}

    monkeypatch.setattr(loop, "time", lambda: started + elapsed)
    monkeypatch.setattr(asyncio, "sleep", tick)
    if command == "update":
        monkeypatch.setattr(updates.dist, "_manifest", lambda *_: {"executable": "trial"})
        monkeypatch.setattr(updates, "_spawn", spawn)
        monkeypatch.setattr(updates, "Client", lambda *_, **kwargs: client)
        intercept(client, monkeypatch, send)
        result = await updates._start_daemon(tmp_path, tmp_path, {"id": "unit"}, "1.0.0")
        assert calls == ["server.ping", "server.status"]
    else:
        monkeypatch.setattr("remote_mng.client.subprocess.Popen", spawn)
        intercept(client, monkeypatch, send)
        result = await client.call("extension.run", {"request_id": "one-submission"})
        assert calls == ["server.ping", "extension.run"]
    assert result["version"] == "1.0.0" and len(launches) == 1
    assert 25 <= elapsed < 26


@pytest.mark.parametrize("exit_code", [None, 17])
async def test_cold_start_distinguishes_exit_from_a_live_process_without_dispatch(tmp_path, monkeypatch, exit_code):
    from types import SimpleNamespace

    client = Client(tmp_path)
    loop = asyncio.get_running_loop()
    started = loop.time()
    elapsed = 0

    async def tick(seconds):
        nonlocal elapsed
        elapsed += seconds
        assert elapsed < 45, "Startup must stay within the editor deadline"

    monkeypatch.setattr(loop, "time", lambda: started + elapsed)
    monkeypatch.setattr(asyncio, "sleep", tick)
    monkeypatch.setattr("remote_mng.client.subprocess.Popen",
                        lambda *a, **k: SimpleNamespace(poll=lambda: exit_code))
    intercept(client, monkeypatch, lambda *_: pytest.fail("The operation was never ready to dispatch"))
    with pytest.raises(RemoteError) as err:
        await client.call("extension.run", {"request_id": "not-started"})
    assert err.value.details["business_input"] == "not_sent"
    assert err.value.details["request_id"] == "not-started"
    if exit_code is None:
        assert 25 < elapsed < 45
        assert err.value.code == "daemon_unreachable" and err.value.details["stage"] == "startup"
    else:
        assert elapsed == 0
        assert err.value.code == "daemon_start_failed" and err.value.details["exit_code"] == exit_code


async def test_contended_startup_returns_a_typed_error_instead_of_a_filelock_timeout(tmp_path, monkeypatch):
    import filelock

    client = Client(tmp_path)
    monkeypatch.setattr("remote_mng.client.subprocess.Popen", lambda *a, **k: pytest.fail("Duplicate start"))

    def contended(*args, **kwargs):
        raise filelock.Timeout("synthetic")

    monkeypatch.setattr(filelock.FileLock, "acquire", contended)
    with pytest.raises(RemoteError) as err:
        await client.ensure()
    assert err.value.code == "daemon_unreachable"
    assert err.value.details["stage"] == "startup"

    # Failing to restart to *read* an earlier receipt says nothing about the original dispatch.
    with pytest.raises(RemoteError) as read_error:
        await client.call("extension.get", {"request_id": "existing"})
    assert "business_input" not in read_error.value.details


@pytest.mark.parametrize("condition", ["absent", "stalled", "maintenance", "wrong_version", "wrong_distribution", "post"])
async def test_extension_preflight_is_distinct_from_a_lost_submission(local_client, monkeypatch, condition):
    calls = []
    request = {"request_id": "editor-1"}

    async def send(info, body, timeout):
        calls.append(body["method"])
        if condition == "stalled" or body["method"] == "extension.run":
            raise TimeoutError
        return {"ok": True, "result": {}}

    intercept(local_client, monkeypatch, send)
    if condition == "absent":
        local_client.info_path.unlink()
    elif condition == "maintenance":
        monkeypatch.delenv("RMG_UPDATE_ID", raising=False)
        atomic_json(local_client.runtime / "update-switch.json", {"id": "test-update"})
    elif condition == "wrong_version":
        atomic_json(local_client.info_path, {**local_client.info(), "version": "another-version"})
    elif condition == "wrong_distribution":
        atomic_json(local_client.info_path, {**local_client.info(), "distribution_stamp": "unrelated"})

    with pytest.raises(RemoteError) as err:
        await local_client.call("extension.run", request)
    code = {"absent": "daemon_not_running", "stalled": "daemon_unreachable",
            "maintenance": "update_in_progress", "wrong_version": "daemon_version_mismatch",
            "wrong_distribution": "distribution_mismatch", "post": "daemon_unreachable"}
    assert err.value.code == code[condition]
    assert err.value.details["request_id"] == request["request_id"]
    if condition == "post":
        assert "business_input" not in err.value.details
        assert err.value.details["outcome"] == "unknown"
        assert calls == ["server.ping", "extension.run"]
    else:
        assert err.value.details["business_input"] == "not_sent"
        assert "extension.run" not in calls
        if condition == "stalled":
            assert calls == ["server.ping", "server.ping"]

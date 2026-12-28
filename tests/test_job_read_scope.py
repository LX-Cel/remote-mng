"""Count real loopback SSH logins for managed job status and recovery."""
import asyncio
import re

import pytest

from remote_mng.core import Manager
from remote_mng.errors import RemoteError
from remote_mng.jobs import JobClient
from test_diagnostic_ssh import Endpoint, server


@pytest.fixture
def helper(monkeypatch):
    probe = Endpoint.process

    async def read(endpoint, process):
        command = process.command
        if command.startswith("rmg_probe="):
            return await probe(endpoint, process)
        match = re.search(r'\$root" (status|list|logs|cancel)(?: ([-\w]+))?', command)
        if not match:
            process.exit(1)
            return
        action, job = match.groups()
        endpoint.commands.append(action)
        if job == "drop":
            process.get_extra_info("connection").abort()
            return
        if job == "held":
            endpoint.started.set()
            await process.wait_closed()
            return
        reply = f"job_id\t{job}\nstate\tsucceeded\nexit_code\t0\n"
        if action == "list":
            reply = "record\tbegin\njob_id\tsingle\nstate\tsucceeded\nrecord\tend\n"
        if action == "logs":
            reply = "offset\t0\nnext_offset\t2\ndata_base64\tb2s=\n"
        process.stdout.write(reply)
        process.exit(0)

    monkeypatch.setattr(Endpoint, "process", read)


@pytest.mark.usefixtures("helper")
async def test_stale_review_blocks_job_reads_and_writes_before_connect(tmp_path):
    async with server(tmp_path, "reviewed") as endpoint:
        manager = Manager(tmp_path / "manager")
        try:
            manager.config.put("board", endpoint.config)
            binding = {"expected_" + k: v for k, v in manager.target_check_binding("board").items()}
            manager.config.put("board", {**endpoint.config, "helper_dir": "/changed"})
            for method, args in [
                (manager.job_list, ()), (manager.job_status, ("one",)), (manager.job_logs, ("one",)),
                (manager.job_cancel, ("one",)), (manager.job_start, ("true",)), (manager.job_cleanup, (["one"],)),
            ]:
                with pytest.raises(RemoteError) as error:
                    await method("board", *args, **binding)
                assert error.value.code == "target_binding_changed"
            assert not endpoint.users
            current = {"expected_" + k: v for k, v in manager.target_check_binding("board").items()}
            assert (await manager.job_list("board", **current))[0]["job_id"] == "single"
        finally:
            await manager.close()


@pytest.mark.usefixtures("helper")
async def test_one_login_per_read_fresh_identity_per_request(tmp_path):
    async with server(tmp_path, "fixture") as endpoint:
        manager = Manager(tmp_path / "manager")
        try:
            manager.config.put("board", {**endpoint.config, "transfer": {"username": "files"}})
            status = await manager.job_status("board", "one")
            assert status["job_id"] == "one" and status["state"] == "succeeded"
            assert endpoint.users == ["terminal"]
            await asyncio.wait_for(endpoint.connections[0].wait_closed(), 2)
            assert (await manager.job_list("board"))[0]["job_id"] == "single"
            assert (await manager.job_logs("board", "one"))["data"] == "ok"
            assert endpoint.users == ["terminal"] * 3
            assert endpoint.commands == ["shell", "status", "shell", "list", "shell", "logs"]
            assert not endpoint.sftp_users
            # Even identical requests own separate bounded connections.
            await asyncio.gather(manager.job_status("board", "one"), manager.job_status("board", "one"))
            assert len(endpoint.connections) == 5 and endpoint.commands.count("status") == 3
            for connection in endpoint.connections:
                await asyncio.wait_for(connection.wait_closed(), 2)
        finally:
            await manager.close()


@pytest.mark.usefixtures("helper")
async def test_dropped_read_does_not_reconnect_or_replay(tmp_path):
    async with server(tmp_path, "drop") as endpoint:
        with pytest.raises(RemoteError):
            await JobClient(endpoint.config).status("drop")
        assert endpoint.users == ["terminal"] and endpoint.commands == ["shell", "status"]
        assert (await JobClient(endpoint.config).status("ok"))["job_id"] == "ok"
        assert endpoint.users == ["terminal"] * 2


@pytest.mark.usefixtures("helper")
async def test_cancelled_observer_releases_the_single_login(tmp_path):
    async with server(tmp_path, "wait") as endpoint:
        endpoint.started = asyncio.Event()
        task = asyncio.create_task(JobClient(endpoint.config).status("held"))
        await asyncio.wait_for(endpoint.started.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(endpoint.connections[0].wait_closed(), 2)
        assert endpoint.users == ["terminal"] and endpoint.commands == ["shell", "status"]


@pytest.mark.usefixtures("helper")
async def test_mutation_and_unconfirmed_shell_are_never_optimized_as_reads(tmp_path):
    async with server(tmp_path, "cancel") as endpoint:
        with pytest.raises(RemoteError) as error:
            await JobClient({**endpoint.config, "shell": "unknown"}).status("one")
        assert error.value.code == "helper_shell_required"
        assert not endpoint.users
        await JobClient(endpoint.config).cancel("one")
        assert endpoint.users == ["terminal"] * 2
        assert endpoint.commands == ["shell", "cancel"]

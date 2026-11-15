"""Recovery evidence at the public RPC and task boundaries."""
import asyncio

import pytest

from remote_mng import transports
from remote_mng.core import Manager
from remote_mng.errors import RemoteError


@pytest.fixture
async def manager(tmp_path):
    instance = Manager(tmp_path)
    instance.config.put("lab", {"host": "127.0.0.1"})
    yield instance
    await instance.close()


async def test_lost_dispatch_result_keeps_operation_and_does_not_repeat(manager, monkeypatch):
    calls = []

    async def accepted(target, command):
        record = manager.new_operation("exec", target)
        calls.append(record["id"])
        raise TypeError("synthetic private response")

    monkeypatch.setattr(manager, "exec_start", accepted)
    manager.taskbook.create("task", "test receipt", "lab")
    params = {"task_id": "task", "method": "exec.start", "params": {"command": "test"}, "request_id": "once"}
    with pytest.raises(RemoteError) as error:
        await manager.dispatch("task.invoke", params)
    assert error.value.code == "dispatch_error"
    assert error.value.details["state"] == "unknown"
    assert error.value.details["operation_id"] == calls[0]
    assert "synthetic private response" not in str(error.value)
    repeated = await manager.dispatch("task.invoke", params)
    assert repeated["duplicate"] and len(calls) == 1
    step = (await manager.dispatch("task.get", {"id": "task"}))["steps"][0]
    assert step["resource"] == {"kind": "operation", "target": "lab", "id": calls[0]}


@pytest.mark.parametrize("method,args", [("exec.start", {"target": "lab"}), ("test.get", {"unexpected": 1})])
async def test_argument_binding_rejects_before_handler(manager, method, args):
    with pytest.raises(RemoteError) as error:
        await manager.dispatch(method, args)
    assert error.value.code == "invalid_params"
    assert not manager.operation_list()


async def test_testing_handler_internal_typeerror_is_uncertain(manager, monkeypatch):
    def handler(id):
        raise TypeError("private detail")

    monkeypatch.setattr(manager.testing, "get", handler)
    with pytest.raises(RemoteError) as error:
        await manager.dispatch("test.get", {"id": "example"})
    assert error.value.code == "dispatch_error"
    assert error.value.details["outcome"] == "unknown"
    assert "private detail" not in str(error.value)


async def test_background_command_receipt_keeps_unknown_on_internal_error(manager, monkeypatch):
    sent = []

    async def execute(cfg, command, timeout):
        sent.append(command)
        raise TypeError("synthetic private response")

    monkeypatch.setattr(transports, "run_command", execute)
    op = await manager.dispatch("exec.start", {"target": "lab", "command": "test"})
    await asyncio.gather(*manager.tasks)
    record = await manager.dispatch("operation.get", {"id": op["id"]})
    assert sent == ["test"] and record["state"] == "unknown"
    assert record["error"]["details"]["operation_id"] == op["id"]
    assert "synthetic private response" not in str(record["error"])


async def test_internal_helper_error_keeps_original_job_id(manager, monkeypatch):
    class Client:
        async def start(self, command, **kwargs):
            raise ValueError("private helper response")

    monkeypatch.setattr(manager, "jobs", lambda target: Client())
    with pytest.raises(RemoteError) as error:
        await manager.dispatch("job.start", {"target": "lab", "command": "test", "job_id": "original"})
    assert error.value.details["job_id"] == "original"
    assert error.value.details["outcome"] == "unknown" and "private helper response" not in str(error.value)
    ref = manager.store.get(error.value.details["operation_id"])
    assert ref["job_id"] == "original" and ref["state"] == "unknown"


@pytest.mark.parametrize("params", [{"cwd": 42}, {"env": ["bad"]}])
async def test_malformed_exec_options_rejected_before_dispatch(manager, params):
    with pytest.raises(RemoteError) as error:
        await manager.dispatch("exec.start", {"target": "lab", "command": "test", **params})
    assert error.value.code == "invalid_params" and error.value.details["business_input"] == "not_sent"
    assert not manager.operation_list()

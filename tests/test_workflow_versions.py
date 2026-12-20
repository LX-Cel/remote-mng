"""Version proofs must pin this launch's complete stdout before managed testing."""
import asyncio
from contextlib import asynccontextmanager
import json
import sys

import asyncssh
import pytest

from remote_mng import cli, mcp_server
from remote_mng.client import Client
from remote_mng.config import atomic_json
from remote_mng.errors import RemoteError
from remote_mng.testing_simulator import CTPSimulator
from remote_mng.workflow_definition import validate_definition
from test_testing_journeys import lab  # noqa: F401
from test_transports import TestSSHServer
from test_workflow_managed_test import save, submit, workflow
from test_workflow_places import LAB
from test_workflow_runner import WORK, step, wait_run


VERSION = "v2.7.0+build.41"


def release():
    return workflow(
        step("built", "local", f"echo '{VERSION}'", capture_version=True, command_mode="checked"),
        step("loaded", "remote", "read-loaded-build", role="lab", needs=["built"], verify_version_from="built"),
        roles=[WORK, LAB],
    )


@pytest.mark.parametrize("observed,reason", [
    (VERSION + "\r\n", None), ("v2.6.0\n", "version_mismatch"), ("", "version_invalid"),
    (VERSION + "\n\n", "version_invalid"), (VERSION + "\nextra", "version_invalid"),
    ("\x1b[32m" + VERSION + "\x1b[0m\n", "version_invalid"), ("rotated", "version_invalid"),
    ("x" * 5000, "version_invalid"), ("unknown", "version_invalid"),
])
async def test_local_build_remote_version_gates_managed_test(lab, tmp_path, monkeypatch, observed, reason):  # noqa: F811
    mgr, simulator, _ = lab
    key = asyncssh.generate_private_key("ssh-ed25519")
    calls = []

    async def read_version(channel):
        calls.append(channel.command)
        channel.stdout.write(observed if observed != "rotated" else "x" * 32 + VERSION)
        channel.exit(0)

    if observed == "rotated":
        monkeypatch.setenv("RMG_MAX_LOG_BYTES", str(2 * len(VERSION)))
    async with await asyncssh.create_server(TestSSHServer, "127.0.0.1", 0, server_host_keys=[key],
                                            process_factory=read_version) as server:
        hosts = tmp_path / "hosts"
        hosts.write_text(f"[127.0.0.1]:{server.get_port()} {key.export_public_key().decode()}", encoding="ascii")
        mgr.config.put("deployed", {"protocol": "ssh", "host": "127.0.0.1", "port": server.get_port(),
                                   "username": "user", "known_hosts": str(hosts), "shell": "posix",
                                   "client_keys": [], "ssh_config": [], "allowed_actions": ["exec"]})
        binding = await save(mgr, release(), project=str(tmp_path), lab="deployed")
        preflight = await mgr.dispatch("workflow.preflight", binding)
        assert preflight["steps"][0]["capture_version"] is True
        assert preflight["steps"][1]["verify_version_from"] == "built"
        assert not calls
        run = await wait_run(mgr.workflows.runner, await submit(mgr, binding))
        built, loaded, test, _ = run["steps"]
        assert built["state"] == "succeeded" and built["evidence"]["version_id"] == VERSION, built
        assert calls == ["read-loaded-build"]
        proof = loaded["evidence"]
        assert proof["expected_version"] == VERSION and proof["version_source"] == "built"
        assert proof.get("reason") == reason, loaded
        if reason:
            assert run["state"] == "failed" and loaded["state"] == "failed"
            assert not simulator.starts and test["state"] == "skipped"
            assert "版本" in loaded["diagnostic"]["reason"]
            if reason == "version_mismatch":
                assert proof["version_id"] == "v2.6.0" and proof["version_matched"] is False
                assert "v2.6.0" in loaded["diagnostic"]["reason"] and VERSION in loaded["diagnostic"]["reason"]
            else:
                assert "version_id" not in proof and not loaded["output"]
        else:
            assert run["state"] == "succeeded"
            assert proof["version_matched"] and proof["version_id"] == VERSION
            assert simulator.starts == [test["resource"]["test_run_id"]]


@pytest.mark.parametrize("change", [
    {"verify_version_from": "absent"}, {"verify_version_from": "loaded"}, {"verify_version_from": ""},
    {"capture_version": True}, {"produces": "/tmp/build"}, {"action": "echo {{steps.built.output}}"},
    {"action": "read-version\nmalformed"}, {"when": "settled"}, {"needs": []}, {"kind": "job"},
])
def test_only_explicit_build_ids_from_upstream_commands_are_eligible(change):
    doc = release()
    doc["steps"][1].update(change)
    with pytest.raises(RemoteError):
        validate_definition(doc)


@pytest.mark.parametrize("capture", [False, 1, "yes", None])
def test_versions_must_be_opted_into(capture):
    doc = release()
    doc["steps"][0]["capture_version"] = capture
    with pytest.raises(RemoteError):
        validate_definition(doc)


@asynccontextmanager
async def server(home):
    client = Client(home, autostart=False)
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "remote_mng", "--home", str(home), "server", "run",
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(30):
            while not await client.healthy(client.info()):
                assert process.returncode is None
                await asyncio.sleep(.05)
        yield
    finally:
        try:
            if process.returncode is None and await client.healthy(client.info()):
                await client.call("server.stop")
        finally:
            try:
                await asyncio.wait_for(process.wait(), 12)
            except TimeoutError:
                process.kill()
                await process.wait()


async def test_cli_and_mcp_same_version_and_test_receipt_after_restart(tmp_path):
    sim = await CTPSimulator(tmp_path / "fixtures").start()
    home = tmp_path / "home"
    parser = cli.build_parser()

    async def command(*args):
        return await cli.dispatch(parser.parse_args(["--json", "--home", str(home), *args]))

    try:
        home.mkdir()
        atomic_json(home / "config.json", sim.document())
        file = tmp_path / "deploy.json"
        doc = workflow(
            step("built", "local", f"echo '{VERSION}'", capture_version=True),
            step("loaded", "local", f"echo '{VERSION}'", needs=["built"], verify_version_from="built"),
            outcome="drop", roles=[WORK],
        )
        file.write_text(json.dumps(doc), encoding="utf-8")
        async with server(home):
            flow = await command("workflow", "save", "--file", str(file), "--request-id", "new")
            fid = flow["id"]
            flow = await command("workflow", "bind", fid, "--revision", str(flow["revision"]),
                                 "--binding", "board=sim-ssh", "--binding", f"project={tmp_path}")
            review = [fid, "--revision", str(flow["revision"])]
            preview = await command("workflow", "preflight", *review)
            assert preview["steps"][1]["verify_version_from"] == "built"
            assert preview["steps"][2]["test_preview"]["test"] == "sim-prbs"
            run = await command("workflow", "run", *review, "--review-token", preview["review_token"],
                                "--request-id", "release")
            rid = run["id"]
            interrupted = await command("workflow", "status", rid, "--wait")
            assert interrupted["state"] == "unknown"
            assert interrupted["steps"][1]["evidence"]["version_matched"]
            tid = interrupted["steps"][2]["resource"]["test_run_id"]
            await asyncio.sleep(.15)
            await command("test", "reconcile", tid)
            async with asyncio.timeout(10):
                while True:
                    current = await command("workflow", "status", rid)
                    if current["steps"][2].get("can_apply_test_result"):
                        break
                    await asyncio.sleep(.08)
            assert current["state"] == "unknown" and current["steps"][3]["state"] == "skipped"
        async with server(home):
            assert (await command("workflow", "request-get", fid, "--request-id", "release"))["id"] == rid
            await command("workflow", "approve", rid, "check", "--test-run-id", tid)
            final = await command("workflow", "status", rid, "--wait")
            assert final["state"] == "succeeded" and final["steps"][2]["evidence"]["verdict"] == "pass"
            same = await mcp_server.create_server(home).call_tool("workflow_approve", {
                "run_id": rid, "step_id": "check", "test_run_id": tid,
            })
            assert same.structured_content["id"] == rid and sim.starts == [tid]
    finally:
        await sim.close()

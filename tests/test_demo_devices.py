"""Exercise the demo through the actual workflow SSH and SFTP transports."""
import asyncio
from pathlib import Path

import asyncssh
import pytest

from remote_mng.demo_devices import devices
from test_workflow_places import DEV, LAB
from test_workflow_runner import definition, manager, step, wait_run  # noqa: F401


async def test_demo_workflow_and_wrong_running_build(manager, tmp_path):  # noqa: F811
    async with devices(tmp_path / "demo") as targets:
        for name, config in targets.items():
            manager.config.put(name, config)
        bindings = {"dev": "demo-build", "lab": "demo-loader"}
        runner = manager.workflows.runner
        digests = set()
        for load in ("load-demo", "load-stale"):
            doc = definition(
                step("build", "remote", "build-demo", role="dev", produces="/out/board.pkg"),
                step("version", "remote", "read-build-id", role="dev", capture_version=True, needs=["build"]),
                step("ship", "transfer", role="lab", from_role="dev", needs=["version"],
                     source="{{steps.build.output}}", destination_dir="/in", overwrite=True),
                step("load", "remote", load + " /in/board.pkg", role="lab", needs=["ship"]),
                step("verify", "remote", "read-running-id", role="lab", needs=["load"], verify_version_from="version"),
                step("finish", "report", "verified", needs=["verify"]),
                roles=[DEV, LAB],
            )
            doc["version"] = 2
            run = await runner.start("demo", doc, bindings, {}, load, 1)
            done = await wait_run(runner, run["id"])
            build, version, ship, loaded, verify, finish = done["steps"]
            assert loaded["state"] == "succeeded", [(s["id"], s["state"], s.get("diagnostic")) for s in done["steps"]]
            assert build["evidence"]["sha256"] == ship["evidence"]["sha256"]
            digests.add(ship["evidence"]["sha256"])
            assert version["output"] == "demo-v2"
            if load == "load-demo":
                assert done["state"] == "succeeded" and verify["evidence"]["version_matched"]
                assert finish["state"] == "succeeded"
            else:
                assert done["state"] == "failed" and verify["evidence"]["version_id"] == "demo-v1"
                assert verify["evidence"]["reason"] == "version_mismatch" and finish["state"] == "skipped"
        assert len(digests) == 2


def connect(target, **overrides):
    options = {k: target[k] for k in ("host", "port", "username", "known_hosts", "client_keys")}
    return asyncssh.connect(config=None, agent_path=None, **{**options, **overrides})


async def test_demo_authentication_confinement_and_shutdown(tmp_path):
    base = tmp_path / "demo"
    base.mkdir()
    async with asyncio.timeout(20), devices(base) as targets:
        dev, lab = targets["demo-build"], targets["demo-loader"]
        assert dev["host"] == lab["host"] == "127.0.0.1"
        with pytest.raises(asyncssh.PermissionDenied):
            await connect(dev, client_keys=lab["client_keys"])
        with pytest.raises(asyncssh.PermissionDenied):
            await connect(dev, client_keys=[], password="unused")
        with pytest.raises(asyncssh.HostKeyNotVerifiable):
            await connect(dev, known_hosts=lab["known_hosts"])
        conn = await connect(dev)
        assert (await conn.run("build-demo; id")).exit_status == 127
        assert (await conn.run("read-build-id")).exit_status == 1
        assert (await conn.run("build-demo")).exit_status == 0
        assert (await conn.run("read-build-id")).stdout == "demo-v2\n"
        with pytest.raises(asyncssh.ChannelOpenError):
            await conn.open_connection("127.0.0.1", lab["port"])
        async with connect(lab) as loader:
            assert (await loader.run("load-demo /in/board.pkg")).exit_status == 1
            async with loader.start_sftp_client() as files:
                for path in ("../demo-loader.key", "/../demo-loader.key", "/in/../demo-loader.key",
                             "/out/board.pkg", "/in/board.pkg:alternate", r"\..\demo-loader.key"):
                    with pytest.raises(asyncssh.SFTPError):
                        await files.open(path, "rb")
                with pytest.raises(asyncssh.SFTPError):
                    await files.symlink("/in/board.pkg", "/in/link")
                with pytest.raises(asyncssh.SFTPError):
                    await files.link("/in/board.pkg", "/in/link")
                with pytest.raises(asyncssh.SFTPError):
                    await files.open("/in/board.pkg", "wb")
    await asyncio.wait_for(conn.wait_closed(), 3)
    assert not Path(dev["client_keys"][0]).exists()
    assert not Path(lab["client_keys"][0]).exists()
    with pytest.raises(OSError):
        await asyncio.open_connection(dev["host"], dev["port"])


async def test_nonempty_demo_directory_is_rejected(tmp_path):
    (tmp_path / "existing").write_text("preserved")
    with pytest.raises(ValueError):
        async with devices(tmp_path):
            pytest.fail("Must not write into existing folders")
    assert (tmp_path / "existing").read_text() == "preserved"

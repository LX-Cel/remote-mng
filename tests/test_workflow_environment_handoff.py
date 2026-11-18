"""Compile and unpack an actual archive across independent loopback SSH/SFTP servers."""
import asyncio
from contextlib import asynccontextmanager
import hashlib
import os

import asyncssh
import pytest

from remote_mng.errors import RemoteError
from remote_mng.core import Manager
from remote_mng.workflow_definition import validate_definition
from test_transports import TestSSHServer
from test_workflow_runner import WORK, definition, manager, step, wait_run  # noqa: F401


@asynccontextmanager
async def shell_host(mgr, root, name):
    """Use a real shell for business commands and an SFTP root unique to this device."""
    key = asyncssh.generate_private_key("ssh-ed25519")

    async def process(channel):
        child = await asyncio.create_subprocess_exec(
            "/bin/sh", "-c", channel.command, cwd=root,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await child.communicate()
        channel.stdout.write(stdout.decode())
        channel.stderr.write(stderr.decode())
        channel.exit(child.returncode)

    async with await asyncssh.create_server(
        TestSSHServer, "127.0.0.1", 0, server_host_keys=[key], process_factory=process,
        sftp_factory=lambda channel: asyncssh.SFTPServer(channel, chroot=str(root)),
    ) as server:
        hosts = root / "known_hosts"
        hosts.write_text(f"[127.0.0.1]:{server.get_port()} {key.export_public_key().decode()}", encoding="ascii")
        mgr.config.put(name, {"protocol": "ssh", "host": "127.0.0.1", "port": server.get_port(),
                              "username": "test", "known_hosts": str(hosts), "shell": "posix",
                              "ssh_config": [], "client_keys": [], "allowed_actions": ["exec", "transfer"]})
        yield


@pytest.mark.skipif(os.name != "posix", reason="Runs the actual POSIX shell and tar on WSL/Linux")
async def test_real_build_archive_handoff_and_load(manager, tmp_path):  # noqa: F811
    dev, lab = tmp_path / "developer", tmp_path / "receiver"
    checkout, drop = dev / "project", lab / "incoming"
    (checkout / "ctp").mkdir(parents=True)
    (dev / "opt").mkdir()
    drop.mkdir(parents=True)
    (dev / "opt/ctp-old.tar.gz").write_bytes(b"stale")
    (checkout / "ctp/load.sh").write_text("echo started >> ../service.log\n", encoding="utf8")
    (checkout / "make.sh").write_text(
        "set -eu\necho build >> build.log\ntar czf ../opt/ctp-main.tar.gz ctp\n"
        "tar czf ../opt/ctp-debug.tar.gz ctp/load.sh\n", encoding="utf8")
    # SSH uses the actual working directory while its SFTP server exposes /incoming.
    (drop / "unpack.sh").write_text(
        'set -eu\n[ "$1" = /incoming/ctp-main.tar.gz ]\ntar xzf "${1##*/}"\necho unpack >> unpack.log\n',
        encoding="utf8")
    roles = [{"key": key, "kind": "device", "label": key} for key in ("dev", "lab")]
    doc = definition(
        step("build", "remote", "sh make.sh", role="dev", cwd=str(checkout), produces="/opt/ctp-*.tar.gz"),
        step("ship", "transfer", role="lab", from_role="dev", source="{{steps.build.output}}",
             destination_dir="/incoming", needs=["build"]),
        step("unpack", "remote", "sh unpack.sh {{steps.ship.output}}", role="lab", cwd=str(drop), needs=["ship"]),
        step("load", "remote", "sh load.sh", role="lab", cwd=str(drop / "ctp"), needs=["unpack"]), roles=roles)
    doc["version"] = 2
    for command in (doc["steps"][0], *doc["steps"][2:]):
        command["command_mode"] = "checked"
    async with shell_host(manager, dev, "compiler"), shell_host(manager, lab, "receiver"):
        call = manager.dispatch
        flow = await call("workflow.save", {"definition": doc})
        review = {"id": flow["id"], "revision": flow["revision"]}
        bound = await call("workflow.bind", {**review, "bindings": {"dev": "compiler", "lab": "receiver"}})
        review["revision"] = bound["revision"]
        preview = await call("workflow.preflight", review)
        assert [s["location"] for s in preview["steps"]] == ["compiler", "receiver", "receiver", "receiver"]
        assert preview["steps"][1]["source_location"] == "compiler"
        start = {**review, "request_id": "archive-deploy"}
        run = await call("workflow.run", start)
        runner = manager.workflows.runner
        paused = await wait_run(runner, run["id"], ["waiting"])
        expected = paused["steps"][0]["resource"]["request_id"]
        assert paused["steps"][0]["candidates"] == ["/opt/ctp-debug.tar.gz", "/opt/ctp-main.tar.gz"]
        assert not list(drop.glob("*.gz"))
        choice = {"run_id": run["id"], "step_id": "build", "path": "/opt/ctp-main.tar.gz",
                  "expected_request_id": expected}
        await call("workflow.select-file", choice)
        assert (await call("workflow.select-file", choice))["id"] == run["id"]
        done = await wait_run(runner, run["id"])
        assert done["state"] == "succeeded", done["steps"]
        assert (await call("workflow.run", start))["id"] == run["id"]
        assert (checkout / "build.log").read_text().splitlines() == ["build"]
        assert (drop / "unpack.log").read_text().splitlines() == ["unpack"]
        assert (drop / "service.log").read_text().splitlines() == ["started"]
        assert [p.name for p in drop.glob("*.gz")] == ["ctp-main.tar.gz"]
        digest = hashlib.sha256((dev / "opt/ctp-main.tar.gz").read_bytes()).hexdigest()
        assert digest == done["steps"][1]["evidence"]["sha256"]
        assert digest == hashlib.sha256((drop / "ctp-main.tar.gz").read_bytes()).hexdigest()


async def test_path_on_another_os_can_be_saved_but_never_dispatched(manager, tmp_path):  # noqa: F811
    foreign = "/opt/package" if os.name == "nt" else r"C:\work\package"
    doc = definition(step("first", "local", "echo compiling"),
                     step("second", "local", "echo extracting", cwd=foreign, needs=["first"]), roles=[WORK])
    doc["version"] = 2
    call = manager.dispatch
    saved = await call("workflow.save", {"definition": doc})
    bound = await call("workflow.bind", {"id": saved["id"], "revision": saved["revision"],
                                        "bindings": {"project": str(tmp_path)}})
    review = {"id": saved["id"], "revision": bound["revision"]}
    for action, args in (("preflight", review), ("run", {**review, "request_id": "one"})):
        with pytest.raises(RemoteError) as caught:
            await call("workflow." + action, args)
        assert caught.value.details["step_id"] == "second"
    assert (await call("workflow.runs", {"id": saved["id"]}))["total"] == 0


def test_cross_device_file_requires_transfer_even_when_both_devices_have_the_path():
    roles = [{"key": key, "kind": "device", "label": key} for key in ("dev", "lab")]
    doc = definition(step("build", "remote", "build", role="dev", produces="/opt/pkg"),
                     step("load", "remote", "load {{steps.build.output}}", role="lab", needs=["build"]), roles=roles)
    doc["version"] = 2
    with pytest.raises(RemoteError, match="先传文件"):
        validate_definition(doc)


async def test_preflight_shows_command_and_overwrite_and_only_checks_current_inputs(manager, tmp_path):  # noqa: F811
    workflow = definition(
        step("build", "local", "echo first\necho second", cwd="out", produces="*.pkg", command_mode="checked"),
        step("send", "transfer", role="other", from_role="project", source="{{steps.build.output}}",
             destination_dir="incoming", needs=["build"], overwrite=True),
        roles=[WORK, {"key": "other", "label": "接收项目", "kind": "workspace"}])
    workflow["version"] = 2
    call = manager.dispatch
    saved = await call("workflow.save", {"definition": workflow})
    bound = await call("workflow.bind", {"id": saved["id"], "revision": saved["revision"],
                                        "bindings": {"project": str(tmp_path), "other": str(tmp_path)}})
    args = {"id": saved["id"], "revision": bound["revision"]}
    with pytest.raises(RemoteError) as missing:
        await call("workflow.preflight", args)
    assert str(tmp_path / "out") in missing.value.message
    assert missing.value.details["field"] == "cwd" and missing.value.details["step_id"] == "build"
    (tmp_path / "out").mkdir()
    preview = await call("workflow.preflight", args)
    assert preview["steps"][0]["action"] == "echo first\necho second"
    assert preview["steps"][0]["command_mode"] == "checked"
    assert preview["steps"][1]["overwrite"] and not (tmp_path / "incoming").exists()
    assert (await call("workflow.runs", {"id": saved["id"]}))["total"] == 0


def test_literal_transfer_pattern_points_back_to_the_input_and_the_producing_step():
    doc = definition(step("build", "local", "echo compiling"),
                     step("ship", "transfer", role="project", from_role="project", source="ctp-*.tgz",
                          destination_dir=".", needs=["build"]), roles=[WORK])
    doc["version"] = 2
    with pytest.raises(RemoteError, match="前面步骤生成的文件") as invalid:
        validate_definition(doc)
    assert invalid.value.details == {"step_id": "ship", "step_number": 2, "field": "source"}


@pytest.mark.parametrize("mode", ["choose-after-restart", "upgrade-while-waiting", "choice-journaled"])
async def test_restart_while_choosing_a_build(tmp_path, monkeypatch, mode):
    home, project = tmp_path / "state", tmp_path / "project"
    project.mkdir()
    (project / "build.py").write_text("from pathlib import Path\nfor p in ('a.pkg','b.pkg'):\n"
                                      "    Path(p).write_bytes(b'first')\n", encoding="utf8")
    doc = definition(step("build", "local", script="build.py", produces="*.pkg"),
                     roles=[WORK], requires=["build.py"])
    doc["version"] = 2
    instance = Manager(home)
    try:
        runner = instance.workflows.runner
        run = await runner.start("choose", doc, {"project": str(project)}, {}, "build-original", 1)
        waiting = await wait_run(runner, run["id"], ["waiting"])
        choice = (run["id"], "build", str(project / "b.pkg"), waiting["steps"][0]["resource"]["request_id"])
        if mode == "choice-journaled":
            monkeypatch.setattr(runner, "_launch", lambda run_id: None)
            await runner.select_file(*choice)
    finally:
        await instance.close()
    instance = Manager(home)
    try:
        runner = instance.workflows.runner
        assert runner.update_blockers()[0]["ids"] == [run["id"]]
        if mode != "upgrade-while-waiting":
            (project / "build.py").unlink()
            if mode == "choose-after-restart":
                await runner.select_file(*choice)
            else:
                # The daemon restarts the saved choice itself. No frontend needs to send it again.
                runner.resume_file_selections()
            done = await wait_run(runner, run["id"])
            assert done["state"] == "succeeded" and done["steps"][0]["output"] == choice[2]
        else:
            assert runner.prepare_update_shutdown("update") == [{"id": run["id"], "state": "stopped"}]
            assert runner.update_blockers() == []
            with pytest.raises(RemoteError, match="未等待"):
                await runner.select_file(*choice)
    finally:
        await instance.close()

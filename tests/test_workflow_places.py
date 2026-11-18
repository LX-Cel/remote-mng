"""Cross-environment workflows exercise the real manager, SSH command and SFTP file channels."""
import hashlib
import os
from contextlib import asynccontextmanager

import asyncssh
import pytest

from remote_mng.workflow_files import local_environment_path
from remote_mng.errors import RemoteError
from test_transports import TestSSHServer
from test_workflow_runner import WORK, definition, manager, step, wait_run  # noqa: F401


DEV = {"kind": "device", "key": "dev", "label": "开发机"}
LAB = {"kind": "device", "key": "lab", "label": "测试机"}


@asynccontextmanager
async def place(mgr, name, root, handle):
    root.mkdir()
    key = asyncssh.generate_private_key("ssh-ed25519")
    commands = []

    async def process(channel):
        command = channel.command or ""
        commands.append(command)
        channel.exit(handle(command))

    async with await asyncssh.create_server(TestSSHServer, "127.0.0.1", 0, server_host_keys=[key],
            process_factory=process, sftp_factory=lambda channel: asyncssh.SFTPServer(channel, chroot=str(root))) as server:
        hosts = root.parent / (name + "-hosts")
        hosts.write_text(f"[127.0.0.1]:{server.get_port()} {key.export_public_key().decode()}", encoding="ascii")
        mgr.config.put(name, {"protocol": "ssh", "host": "127.0.0.1", "port": server.get_port(),
                              "username": "user", "known_hosts": str(hosts), "shell": "posix",
                              "client_keys": [], "ssh_config": [], "allowed_actions": ["exec", "transfer"]})
        yield commands


@pytest.mark.parametrize("scenario", ["success", "ambiguous", "changed", "unchanged", "unpack_failed"])
async def test_two_devices_transfer_only_this_build_then_load(manager, tmp_path, scenario):  # noqa: F811
    dev, lab = tmp_path / "development", tmp_path / "test-host"
    build_bytes = b"package from the current build"
    staging_at_unpack = []

    def build(command):
        if command != "build":
            return 17
        if scenario != "unchanged":
            (dev / "opt/ctp-new.pkg").write_bytes(build_bytes)
        if scenario in {"ambiguous", "changed"}:
            (dev / "opt/ctp-extra.pkg").write_bytes(b"alternate")
        return 0

    def deploy(command):
        if "unpack " in command:
            staging_at_unpack.append(list((runner.root / run["id"] / "uploads").glob("*")))
            if "/drop/ctp-new.pkg" not in command or (lab / "drop/ctp-new.pkg").read_bytes() != build_bytes:
                return 33
            return 31 if scenario == "unpack_failed" else 0
        return 0 if command == "load" else 19

    async with place(manager, "compile", dev, build) as sent_dev, place(manager, "target", lab, deploy) as sent_lab:
        (dev / "opt").mkdir()
        (dev / "opt/ctp-old.pkg").write_bytes(b"left behind")
        (lab / "drop").mkdir()
        doc = definition(
            step("build", "remote", "build", role="dev", produces="/opt/ctp-*.pkg"),
            step("send", "transfer", role="lab", needs=["build"], from_role="dev", source="{{steps.build.output}}", destination_dir="/drop"),
            step("unpack", "remote", "unpack {{steps.send.output}}", role="lab", needs=["send"]),
            step("load", "remote", "load", role="lab", needs=["unpack"]), roles=[DEV, LAB])
        doc["version"] = 2
        runner = manager.workflows.runner
        bindings = {"dev": "compile", "lab": "target"}
        args = ("deploy", doc, bindings, {}, "same-initial-request", 1)
        run = await runner.start(*args)
        # Lose the launch reply. Looking up and repeating this request finds the same run.
        assert runner.request_get("deploy", "same-initial-request")["id"] == (await runner.start(*args))["id"] == run["id"]
        if scenario in {"ambiguous", "changed"}:
            waiting = await wait_run(runner, run["id"], ["waiting"])
            origin = waiting["steps"][0]
            assert origin["candidates"] == ["/opt/ctp-extra.pkg", "/opt/ctp-new.pkg"]
            assert sent_lab == [] and not list((lab / "drop").iterdir())
            if scenario == "changed":
                (dev / "opt/ctp-new.pkg").write_bytes(b"replacement")
            req = origin["resource"]["request_id"]
            await runner.select_file(run["id"], "build", "/opt/ctp-new.pkg", req)
            assert (await runner.select_file(run["id"], "build", "/opt/ctp-new.pkg", req))["id"] == run["id"]
        done = await wait_run(runner, run["id"])
        assert sent_dev == ["build"]
        if scenario in {"unchanged", "changed"}:
            assert done["steps"][0]["state"] == "failed", done
            assert done["steps"][0]["evidence"]["command_completed"]
            assert sent_lab == [] and not list((lab / "drop").iterdir())
        else:
            assert done["steps"][0]["output"] == "/opt/ctp-new.pkg"
            assert done["steps"][1]["output"] == "/drop/ctp-new.pkg"
            assert done["steps"][1]["evidence"]["sha256"] == hashlib.sha256(build_bytes).hexdigest()
            assert (lab / "drop/ctp-new.pkg").read_bytes() == build_bytes
            assert not (lab / "drop/ctp-old.pkg").exists()
            upload = manager.store.get(done["steps"][1]["resource"]["upload_operation_id"])
            assert upload["local_path"] == str(runner.root / run["id"] / "artifacts" / "step-build")
            assert staging_at_unpack == [[]]
            assert sum("unpack " in cmd for cmd in sent_lab) == 1
            assert sent_lab.count("load") == (0 if scenario == "unpack_failed" else 1)
        assert done["state"] == ("succeeded" if scenario in ("success", "ambiguous") else "failed")


async def test_absolute_local_output_outside_workspace_uses_native_paths(manager, tmp_path):  # noqa: F811
    project, opt, dest = [tmp_path / n for n in ("repository", "outside", "receiver")]
    for directory in (project, opt, dest):
        directory.mkdir()
    (opt / "old.pkg").write_bytes(b"old")
    emitted = opt / "built.pkg"
    script = "from pathlib import Path\nPath(" + repr(str(emitted)) + ").write_bytes(b'new')"
    doc = definition(step("build", "local", script="make.py", cwd=str(opt), produces=str(opt / "*.pkg")),
                     step("send", "transfer", role="other", needs=["build"], from_role="project",
                          source="{{steps.build.output}}", destination_dir="."),
                     roles=[WORK, {"key": "other", "kind": "workspace", "label": "接收目录"}], requires=["make.py"])
    doc["version"] = 2
    runner = manager.workflows.runner
    bindings = {"project": str(project), "other": str(dest)}
    run = await runner.start("local", doc, bindings, {"make.py": script}, "id", 1)
    done = await wait_run(runner, run["id"])
    assert done["state"] == "succeeded", done
    assert done["steps"][0]["output"] == str(emitted)
    assert (dest / "built.pkg").read_bytes() == b"new" and not (dest / "old.pkg").exists()
    with pytest.raises(RemoteError):
        local_environment_path(project, "/opt/build" if os.name == "nt" else r"C:\repo\build")


@pytest.mark.parametrize("lost_phase", ["download", "upload"])
async def test_lost_transfer_reply_uses_only_original_file_operation(manager, tmp_path, monkeypatch, lost_phase):  # noqa: F811
    dev, lab = tmp_path / "dev", tmp_path / "lab"
    doc = definition(step("send", "transfer", role="lab", from_role="dev",
                          source="/payload", destination_dir="/"), roles=[DEV, LAB])
    doc["version"] = 2
    async with place(manager, "compile", dev, lambda cmd: 19), place(manager, "target", lab, lambda cmd: 19):
        (dev / "payload").write_bytes(b"verified bytes")
        start = manager.transfer_start
        lookup = manager.operation_request_get
        sent, queried = [], []

        async def lose_reply(*args, **kwargs):
            operation = await start(*args, **kwargs)
            sent.append((operation["direction"], operation["request_id"]))
            if operation["direction"] == lost_phase:
                raise ConnectionResetError("lost reply after dispatch")
            return operation

        def query(request):
            queried.append(request)
            return lookup(request)

        monkeypatch.setattr(manager, "transfer_start", lose_reply)
        monkeypatch.setattr(manager, "operation_request_get", query)
        runner = manager.workflows.runner
        run = await runner.start("relay", doc, {"dev": "compile", "lab": "target"}, {}, "once", 1)
        done = await wait_run(runner, run["id"])
        assert done["state"] == "succeeded", done
        assert [direction for direction, _ in sent] == ["download", "upload"]
        assert queried == [dict(sent)[lost_phase]]
        assert (lab / "payload").read_bytes() == b"verified bytes"


@pytest.mark.skipif(os.name != "nt", reason="Cross-filesystem filename rules on a Windows receiver")
async def test_remote_name_is_one_filename_on_windows_receiver(manager, tmp_path):  # noqa: F811
    repo = tmp_path / "project"
    repo.mkdir()
    path = "/opt/" + str(tmp_path / "elsewhere.pkg")
    doc = definition(step("send", "transfer", role="project", from_role="dev", source=path,
                          destination_dir="."), roles=[DEV, WORK])
    doc["version"] = 2
    async with place(manager, "compile", tmp_path / "dev", lambda cmd: 11):
        runner = manager.workflows.runner
        run = await runner.start("relay", doc, {"dev": "compile", "project": str(repo)}, {}, "once", 1)
        done = await wait_run(runner, run["id"])
        assert done["state"] == "failed"
        assert "Windows 接收目录" in done["steps"][0]["error"]["message"]
        assert manager.store.list("transfer") == []


async def test_changed_private_snapshot_prevents_destination_write(manager, tmp_path):  # noqa: F811
    project, lab = tmp_path / "repo", tmp_path / "lab"
    project.mkdir()
    script = "from pathlib import Path\nPath('built.pkg').write_bytes(b'original')"
    doc = definition(step("build", "local", script="build.py", produces="built.pkg"),
                     step("hold", "confirm", needs=["build"]),
                     step("send", "transfer", role="lab", from_role="project", needs=["hold"],
                          source="{{steps.build.output}}", destination_dir="/"),
                     roles=[WORK, LAB], requires=["build.py"])
    doc["version"] = 2
    async with place(manager, "target", lab, lambda cmd: 11):
        runner = manager.workflows.runner
        run = await runner.start("frozen", doc, {"project": str(project), "lab": "target"},
                                 {"build.py": script}, "once", 1)
        await wait_run(runner, run["id"], ["waiting"])
        frozen = runner.root / run["id"] / "artifacts" / "step-build"
        frozen.write_bytes(b"changed")
        await runner.approve(run["id"], "hold")
        done = await wait_run(runner, run["id"])
        assert done["state"] == "failed"
        assert manager.store.list("transfer") == [] and not (lab / "built.pkg").exists()


async def test_migrated_local_output_supplies_original_named_upload(manager, tmp_path):  # noqa: F811
    project, emitted, lab = tmp_path / "repo", tmp_path / "release-v2.pkg", tmp_path / "receiver"
    project.mkdir()
    script = "from pathlib import Path\nPath(" + repr(str(emitted)) + ").write_bytes(b'compiled here')"
    doc = definition(step("build", "local", script="build.py", produces=str(tmp_path / "release-*.pkg")),
                     step("hold", "confirm", needs=["build"]),
                     step("send", "transfer", role="lab", workspace="project", needs=["hold"],
                          source="{{steps.build.output}}", destination="/accepted.pkg"),
                     roles=[WORK, LAB], requires=["build.py"])
    doc["version"] = 2
    async with place(manager, "target", lab, lambda cmd: 11):
        runner = manager.workflows.runner
        run = await runner.start("old-upload", doc, {"project": str(project), "lab": "target"},
                                 {"build.py": script}, "once", 1)
        await wait_run(runner, run["id"], ["waiting"])
        # Another build replaces the file before the original, explicitly named upload.
        emitted.write_bytes(b"another build")
        await runner.approve(run["id"], "hold")
        done = await wait_run(runner, run["id"])
        assert done["state"] == "succeeded", done
        assert done["steps"][2]["output"] == "/accepted.pkg"
        assert (lab / "accepted.pkg").read_bytes() == b"compiled here"
        assert not (lab / emitted.name).exists()


@pytest.mark.parametrize(("existing", "overwrite", "expected_state"), [
    (b"old", False, "waiting"), (b"same", False, "succeeded"), (b"old", True, "succeeded")])
async def test_local_receiver_respects_conflict_choice(manager, tmp_path, existing, overwrite, expected_state):  # noqa: F811
    repo = tmp_path / "project"
    repo.mkdir()
    doc = definition(step("copy", "transfer", role="project", from_role="dev", source="/product.bin",
                          destination_dir=".", overwrite=overwrite), roles=[DEV, WORK])
    doc["version"] = 2
    async with place(manager, "compile", tmp_path / "dev", lambda cmd: 11):
        (tmp_path / "dev/product.bin").write_bytes(b"same")
        destination = repo / "product.bin"
        destination.write_bytes(existing)
        runner = manager.workflows.runner
        run = await runner.start("copy", doc, {"dev": "compile", "project": str(repo)}, {}, "once", 1)
        done = await wait_run(runner, run["id"], [expected_state])
        assert done["state"] == expected_state, done
        if expected_state == "waiting":
            assert done["steps"][0]["conflict"]["destination_bytes"] == len(existing)
            assert destination.read_bytes() == existing
        else:
            assert done["steps"][0]["output"] == str(destination)
            assert destination.read_bytes() == b"same"

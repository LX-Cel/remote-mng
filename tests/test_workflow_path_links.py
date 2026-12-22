"""A change of test bench must not replay work or retain a previous bench's paths."""
import pytest

from remote_mng.errors import RemoteError
from remote_mng.workflow_definition import validate_definition
from remote_mng.workflow_run_config import edited_definition, normalize_settings, settings_snapshot
from test_workflow_runner import WORK, DEVICE, definition, manager, step, wait_run  # noqa: F401


def example():
    doc = definition(
        step("build", "local", "echo built", cwd="src", produces="src/out/app-*.tgz"),
        step("send", "transfer", from_role="project", source="{{steps.build.output}}",
             destination_dir="/data", needs=["build"]),
        step("extract", "remote", "tar -xf {{steps.send.output}}", cwd="/data", needs=["send"]),
        step("launch", "remote", "./start", cwd="/data/app", needs=["extract"]),
        roles=[WORK, DEVICE],
    )
    doc["version"] = 2
    doc["path_links"] = [
        {"source": "send.destination_dir", "target": "extract.cwd", "suffix": ""},
        {"source": "send.destination_dir", "target": "launch.cwd", "suffix": "app"},
        {"source": "build.cwd", "target": "build.produces", "suffix": "out/app-*.tgz"},
    ]
    return doc


def test_move_legacy_workspace_transfer_in_a_version_two_task():
    doc = definition(
        step("build", "local", "echo built", cwd="build"),
        step("ship", "transfer", workspace="project", source="build/file.bin",
             destination="/incoming/file.bin", needs=["build"]),
        roles=[WORK, DEVICE],
    )
    doc["version"] = 2
    record = {"definition": validate_definition(doc), "bindings": {"project": "/dev", "board": "A"}}
    settings = {"paths": {"build": {"cwd": "out"}},
                "path_links": [{"source": "build.cwd", "target": "ship.source", "suffix": "file.bin"}]}
    moved, _ = edited_definition(record, normalize_settings(settings), {})
    assert moved["steps"][1]["source"] == "out/file.bin"
    assert moved["steps"][1]["destination"] == "/incoming/file.bin"
    assert doc["steps"][1]["source"] == "build/file.bin"
    saved = settings_snapshot(moved, record["bindings"], {})
    assert edited_definition(record, saved, {})[0] == moved


def test_move_literal_command_directory_is_reviewable_and_round_trips():
    action = "cd /opt/app\ntar -xf /opt/app/package.tar.gz\n./start"
    doc = definition(step("load", "remote", action), roles=[DEVICE])
    record = {"definition": doc, "bindings": {"board": "A"}}
    _, config = edited_definition(record, {"bindings": {"board": "B"}}, {})
    assert [f["field"] for f in config["missing_paths"]] == ["command_dir"]
    settings = {"paths": {"load": {"command_dir": "/srv/app"}}}
    moved, config = edited_definition(record, normalize_settings(settings), {})
    expected = "cd /srv/app && tar -xf /srv/app/package.tar.gz && ./start"
    assert moved["steps"][0]["action"] == config["fields"][0]["command"] == expected
    assert settings_snapshot(moved, record["bindings"], {})["paths"] == settings["paths"]
    assert doc["steps"][0]["action"] == action
    assert edited_definition(record, {}, {})[0]["steps"][0]["action"] == action
    same = {"bindings": {"board": "B"}, "paths": {"load": {"command_dir": "/opt/app"}}}
    assert edited_definition(record, same, {})[0]["steps"][0]["action"] == action.replace("\n", " && ")
    doc["steps"][0]["command_mode"] = "checked"
    assert edited_definition(record, settings, {})[0]["steps"][0]["action"] == expected.replace(" && ", "\n")
    for unsafe in ("/tmp/x\necho", "/tmp/x;reboot", "/tmp/../app", "/tmp/$env", "/tmp/x y", "/", "./dir"):
        with pytest.raises(RemoteError):
            edited_definition(record, normalize_settings({"paths": {"load": {"command_dir": unsafe}}}), {})


@pytest.mark.parametrize("action", [
    "cd /app\ncp /app-old/a .", "cd /app\necho $PATH", "cd /app && cd /other",
    "cd /app\ncat '../env'", "cd /app\ncat /app/../env", "cd /app\n./start | tee output",
    "cd /app\n/app/run", "cd /app\nsh -c 'echo secret'", "cd /app\nrm -f *",
    "cd /app\ntar xf /other/pkg", "cd /app\n./load --dest=/other/pkg",
])
def test_no_inferred_rewrite_of_complex_commands(action):
    doc = definition(step("load", "remote", action), roles=[DEVICE])
    record = {"definition": doc, "bindings": {"board": "A"}}
    data, config = edited_definition(record, {}, {})
    assert not config["fields"] and data["steps"][0]["action"] == action
    with pytest.raises(RemoteError):
        edited_definition(record, {"paths": {"load": {"command_dir": "/new"}}}, {})


def test_switch_only_asks_for_root_and_history_is_reusable():
    doc = validate_definition(example())
    rec = {"definition": doc, "bindings": {"project": "/dev", "board": "A"}}
    settings = {"bindings": {"board": "B"}}
    _, missing = edited_definition(rec, settings, {})
    assert [row["step_id"] for row in missing["missing_paths"]] == ["send"]
    assert all(f["value"] is None for f in missing["fields"] if f["role"] == "board")
    settings["paths"] = {"send": {"destination_dir": "/srv/files"}, "build": {"cwd": "src2"}}
    actual, _ = edited_definition(rec, settings, {})
    assert actual["steps"][2]["cwd"] == "/srv/files"
    assert actual["steps"][3]["cwd"] == "/srv/files/app"
    assert actual["steps"][0]["produces"] == "src2/out/app-*.tgz"
    packed = settings_snapshot(actual, {"board": "B", "project": "/dev"}, {"board": {"target_generation": "g"}})
    assert "launch" not in packed["paths"]
    assert edited_definition(rec, normalize_settings(packed), {})[0] == actual
    assert doc == example()
    packed["path_links"] = [{"source": "extract.cwd", "target": "launch.cwd", "suffix": "app"}]
    packed["paths"]["extract"] = {"cwd": "/mnt/shell"}
    split, _ = edited_definition(rec, packed, {})
    assert split["steps"][1]["destination_dir"] == "/srv/files"
    assert split["steps"][3]["cwd"] == "/mnt/shell/app"


@pytest.mark.parametrize("change", [
    {"suffix": "../outside"}, {"suffix": "C:/tmp"}, {"suffix": "/tmp"}, {"suffix": "\\secret"},
    {"source": "build.cwd"}, {"source": "launch.cwd"}, {"source": "send.source"},
    {"target": "launch.cwd"}, {"target": "extract.action"}, {"target": "extract.cwd", "suffix": "wrong"},
])
def test_invalid_links_are_rejected(change):
    doc = example()
    doc["path_links"][0].update(change)
    with pytest.raises(RemoteError):
        validate_definition(doc)


async def test_public_command_option_pinned_in_preflight_and_run(manager, tmp_path):  # noqa: F811
    doc = definition(step("show", "local", "echo",
                          argument={"label": "模式", "options": ["debug", "release"], "default_option": "debug"}), roles=[WORK])
    doc["version"] = 2
    call = manager.dispatch
    saved = await call("workflow.save", {"definition": doc})
    bound = await call("workflow.bind", {"id": saved["id"], "revision": saved["revision"],
                                          "bindings": {"project": str(tmp_path)}})
    body = {"id": bound["id"], "revision": bound["revision"]}
    settings = {"arguments": {"show": "release"}}
    preview = await call("workflow.preflight", {**body, "run_settings": settings})
    assert preview["steps"][0]["action"] == "echo release"
    for value in ["debug;echo other", "not_chosen", "$(bad)", "debug\nexit"]:
        with pytest.raises(RemoteError):
            await call("workflow.preflight", {**body, "run_settings": {"arguments": {"show": value}}})
    request = {**body, "review_token": preview["review_token"], "request_id": "one"}
    with pytest.raises(RemoteError, match="变更"):
        await call("workflow.run", request)
    run = await call("workflow.run", {**request, "run_settings": settings})
    result = await wait_run(manager.workflows.runner, run["id"])
    assert result["state"] == "succeeded"
    assert result["steps"][0]["output"].strip() == "release"
    assert result["run_settings"]["arguments"] == settings["arguments"]
    assert (await call("workflow.run", {**request, "run_settings": settings}))["id"] == run["id"]

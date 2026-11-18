"""Share a workflow between two independent managers through the actual rmg CLI."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

from smoke_manager import start_manager

from remote_mng.config import atomic_json
from remote_mng.runtime import subprocess_environment


SCRIPT = "scripts/write_marker.py"
MARKER = "workflow-result.txt"


def require(value, message):
    if not value:
        raise AssertionError(message)


@contextmanager
def manager_cli(binary, base):
    """Each user has an independent state directory, shell profile and Skill directory."""
    home = base / "state"
    profile = base / "profile"
    profile.mkdir(parents=True)
    env = subprocess_environment(independent=True)
    env.update(RMG_HOME=str(home), HOME=str(profile), USERPROFILE=str(profile),
               LOCALAPPDATA=str(profile / "Local"), APPDATA=str(profile / "Roaming"),
               XDG_CONFIG_HOME=str(profile / ".config"), CLAUDE_CONFIG_DIR=str(profile / ".claude"))

    def cli(*args, expected_exit=0):
        result = subprocess.run([str(binary), "--json", "--home", str(home), *map(str, args)],
                                cwd=base, env=env, capture_output=True, encoding="utf-8", timeout=90)
        if result.returncode != expected_exit:
            raise AssertionError(f"{args[:2]} failed ({result.returncode}): "
                                 f"{(result.stderr or result.stdout)[:1200]}")
        return json.loads(result.stdout)

    manager = asyncio.run(start_manager(binary, home, base, env))
    try:
        yield cli
    finally:
        try:
            cli("server", "stop")
            manager.wait(timeout=15)
        finally:
            if manager.poll() is None:
                manager.kill()
                manager.wait(timeout=15)


def script_text(message):
    return ("from pathlib import Path\n"
            f"with Path({MARKER!r}).open('a', encoding='utf-8') as output:\n"
            f"    print({message!r}, file=output)\n")


def definition():
    return {
        "format": "remote-mng.workflow", "version": 1, "name": "共享脚本", "description": "",
        "roles": [{"key": "project", "label": "项目目录", "kind": "workspace"}], "requires": [SCRIPT],
        "steps": [{"id": "write", "label": "写入验收结果", "kind": "local", "role": "project",
                   "script": SCRIPT, "needs": [], "when": "success"}],
    }


def export_workflow(cli, directory, project, files, checks):
    script = project / SCRIPT
    script.parent.mkdir(parents=True)
    script.write_bytes(script_text("from-package").encode("utf-8"))
    spec = directory / "definition.json"
    spec.write_text(json.dumps(definition(), ensure_ascii=False), encoding="utf-8")
    record = cli("workflow", "save", "--file", spec, "--request-id", "author-create")
    bound = cli("workflow", "bind", record["id"], "--revision", record["revision"],
                "--binding", f"project={project}")
    for with_scripts, path in files.items():
        args = ["--script", SCRIPT] if with_scripts else []
        exported = cli("workflow", "export", record["id"], "--revision", bound["revision"],
                       "--output", path, *args)
        require(hashlib.sha256(path.read_bytes()).hexdigest() == exported["sha256"], "Export digest mismatch")
    require(json.loads(files[False].read_bytes()) == definition(), "Template contained sender metadata")
    require(cli("workflow", "runs")["total"] == 0, "Export executed a workflow")
    checks.extend(["template_without_bindings_or_history", "export_selected_project_script"])


def import_workflow(cli, package, with_scripts, checks):
    preview = cli("workflow", "import", package)
    if with_scripts:
        info, = preview["scripts"]
        source = script_text("from-package")
        require(info["path"] == SCRIPT and info["content"] == source
                and info["sha256"] == hashlib.sha256(source.encode()).hexdigest(), "Incorrect script preview")
        require(not preview["missing"], "Packaged script reported missing")
    else:
        require(preview["scripts"] == [] and preview["missing"] == [SCRIPT], "Incorrect template requirements")
    key = "import-bundle" if with_scripts else "import-template"
    args = ["workflow", "import", package, "--apply", "--sha256", preview["sha256"], "--request-id", key]
    record = cli(*args)
    require(record["bindings"] == {} and record["binding_generations"] == {}, "Received private bindings")
    require(cli(*args)["id"] == record["id"], "Retried import created another workflow")
    checks.append(key + "_preview_unbound_idempotent")
    return record


def export_places(cli, directory):
    development = {"key": "development", "label": "开发环境", "kind": "workspace"}
    test = {"key": "test", "label": "测试环境", "kind": "workspace"}
    commands = (
        "Add-Content compiled 'once'\nSet-Content out/package-one.bin 'one'\nSet-Content out/package-two.bin 'two'"
        if os.name == "nt" else
        "printf 'once\\n' >> compiled\nprintf 'one\\n' > out/package-one.bin\nprintf 'two\\n' > out/package-two.bin"
    )
    make = {"id": "build", "label": "编译", "kind": "local", "role": "development", "action": commands,
            "when": "success", "needs": [], "command_mode": "checked", "produces": "out/package-*.bin"}
    copy = {"id": "copy", "label": "传包", "kind": "transfer", "role": "test", "needs": ["build"],
            "when": "success", "from_role": "development", "source": "{{steps.build.output}}", "destination_dir": "incoming"}
    doc = {"format": "remote-mng.workflow", "version": 2, "name": "异地编译产物", "description": "",
           "roles": [development, test], "requires": [], "steps": [make, copy]}
    path = directory / "places.json"
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    saved = cli("workflow", "save", "--file", path, "--request-id", "author-places")
    share = directory / "places.rmg-flow.json"
    cli("workflow", "export", saved["id"], "--revision", saved["revision"], "--output", share)
    require(json.loads(share.read_bytes()) == doc, "A shared places definition changed")
    return share


def run_places(cli, directory, share, checks):
    development, test = directory / "development", directory / "test"
    output, incoming = development / "out", test / "incoming"
    output.mkdir(parents=True)
    incoming.mkdir(parents=True)
    (output / "package-old.bin").write_bytes(b"old")
    digest = cli("workflow", "import", share)["sha256"]
    saved = cli("workflow", "import", share, "--apply", "--sha256", digest, "--request-id", "receive-places")
    require(not saved["bindings"], "A shared workflow must be bound to the recipient's environments")
    bound = cli("workflow", "bind", saved["id"], "--revision", saved["revision"],
                "--binding", f"development={development}", "--binding", f"test={test}")
    run = cli("workflow", "run", saved["id"], "--revision", bound["revision"], "--request-id", "start-places")
    waiting = cli("workflow", "status", run["id"], "--wait", "--wait-timeout", 45)
    step = waiting["steps"][0]
    expected = {output / "package-one.bin", output / "package-two.bin"}
    require(waiting["state"] == "waiting" and {Path(p) for p in step.get("candidates", [])} == expected
            and not list(incoming.iterdir()), "Candidate screening included old files, omitted a new file or dispatched early")
    chosen = next(p for p in step["candidates"] if Path(p).name == "package-two.bin")
    package = incoming / Path(chosen).name
    package.write_bytes(b"recipient copy")
    select = ["workflow", "select-file", run["id"], step["id"], "--path", chosen,
              "--expected-request-id", step["resource"]["request_id"]]
    cli(*select)
    pending = cli("workflow", "status", run["id"], "--wait", "--wait-timeout", 45)
    transfer = pending["steps"][1]
    conflict = transfer["conflict"]
    require(pending["state"] == "waiting" and Path(conflict["destination_path"]) == package
            and conflict["destination_sha256"] == hashlib.sha256(b"recipient copy").hexdigest()
            and conflict["source_sha256"] == hashlib.sha256(Path(chosen).read_bytes()).hexdigest()
            and package.read_bytes() == b"recipient copy", "Conflict did not identify and preserve the original file")
    resolve = ["workflow", "resolve-conflict", run["id"], transfer["id"], "--expected-request-id",
               transfer["resource"]["request_id"], "--conflict-id", conflict["id"], "--decision", "overwrite"]
    cli(*resolve)
    final = cli("workflow", "status", run["id"], "--wait", "--wait-timeout", 45)
    cli(*resolve)  # Recover the exact decision after its response is lost.
    cli(*select)  # The first selection's response might never reach the caller.
    require(final["state"] == "succeeded" and cli("workflow", "request-get", saved["id"], "--request-id", "start-places")["id"] == run["id"],
            "The selected workflow could not be recovered using its original request")
    package, = incoming.iterdir()
    require(package.name == "package-two.bin" and package.read_bytes() == Path(chosen).read_bytes()
            and (development / "compiled").read_text().splitlines() == ["once"], "Wrong environment, bytes or execution count")
    checks.extend(["share_and_bind_places_on_recipient", "exclude_old_package_and_choose_new_output",
                   "verify_cross_environment_package_without_recompiling", "resolve_filename_conflict_once"])


def diagnose_build(cli, directory, checks):
    project = directory / "failing compiler"
    project.mkdir()
    if os.name == "nt":
        compile_command = "cmd /c build.cmd"
        (project / "build.cmd").write_text(
            "@echo off\necho build>>build.log\nif exist sdk.ready exit /b 0\n"
            "echo fatal: sdk.ready missing 1>&2\nfor /l %%i in (1,1,800) do echo warning %%i 1>&2\nexit /b 23\n",
            encoding="ascii",
        )
    else:
        compile_command = "sh build.sh"
        (project / "build.sh").write_text(
            "echo build >> build.log\n[ -f sdk.ready ] && exit 0\n"
            "echo 'fatal: sdk.ready missing' >&2\ni=0\nwhile [ \"$i\" -lt 800 ]; do "
            "echo \"warning $i\" >&2; i=$((i+1)); done\nexit 23\n", encoding="ascii",
        )
    doc = {"format": "remote-mng.workflow", "version": 2, "name": "编译诊断", "description": "",
           "roles": [{"kind": "workspace", "key": "dev", "label": "开发环境"}], "requires": [], "steps": []}
    for sid, action, needs in (("prepare", "echo prepare >> prepare.log", []),
                               ("compile", "echo starting\n" + compile_command, ["prepare"]),
                               ("verify", "echo verify >> verify.log", ["compile"])):
        doc["steps"].append({"kind": "local", "role": "dev", "id": sid, "label": sid,
                             "needs": needs, "when": "success", "action": action, "command_mode": "checked"})
    definition = directory / "compile-diagnostics.json"
    definition.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    flow = cli("workflow", "save", "--file", definition, "--request-id", "write-compile")
    bound = cli("workflow", "bind", flow["id"], "--revision", flow["revision"], "--binding", f"dev={project}")

    def failed_build(request_id):
        run = cli("workflow", "run", flow["id"], "--revision", bound["revision"], "--request-id", request_id)
        result = cli("workflow", "status", run["id"], "--wait", expected_exit=1)
        require(result.get("state") == "failed", f"Expected a failed run, got {result.get('error') or result.get('state')}")
        build = result["steps"][1]
        require(build["state"] == "failed" and
                result["steps"][2]["state"] == "skipped", "Build error or undispatched verification was lost")
        diagnostic = build["diagnostic"]
        require(diagnostic["line_number"] == 2 and diagnostic["command"] == compile_command and
                diagnostic["exit_code"] == 23 and diagnostic["stderr_truncated"] and
                "fatal: sdk.ready missing" in diagnostic["excerpt"],
                "Diagnostic does not describe the actual failing command and stderr range")
        original = next(log["id"] for log in diagnostic["logs"] if log["kind"] == "operation")
        require(original == build["resource"]["operation_id"] and
                "fatal: sdk.ready missing" in cli("operation", "logs", original, "--stream", "stderr", "--limit", 512,
                                                 expected_exit=1)["data"],
                "Earliest compiler error is missing from the original operation log")
        return result

    def count(name):
        # PowerShell versions differ in the encoding used by redirection.
        return (project / name).read_bytes().count(b"\n")

    first = failed_build("first-failure")
    (project / "sdk.ready").touch()
    retry = first["retryable_step"]
    args = ["workflow", "retry", first["id"], retry["id"], "--expected-request-id", retry["request_id"]]
    cli(*args)
    recovered = cli("workflow", "status", first["id"], "--wait")
    require(recovered["state"] == "succeeded" and cli(*args)["id"] == first["id"] and
            [count(p) for p in ("prepare.log", "build.log", "verify.log")] == [1, 2, 1],
            "Retry or its lost receipt replayed a completed step")
    (project / "sdk.ready").unlink()
    stale = failed_build("needs-edit")
    doc["steps"][1]["action"] = "echo corrected"
    definition.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    updated = cli("workflow", "save", "--file", definition, "--id", flow["id"], "--revision", bound["revision"],
                  "--request-id", "correct-compile")
    recorded = cli("workflow", "status", stale["id"], expected_exit=1)
    rejected = cli("workflow", "retry", stale["id"], "compile", "--expected-request-id",
                   stale["retryable_step"]["request_id"], expected_exit=1)
    require(recorded["revision_changed"] and recorded["current_revision"] == updated["revision"] and
            not recorded.get("retryable_step") and rejected["error"]["code"] == "workflow_conflict" and
            [count(p) for p in ("prepare.log", "build.log", "verify.log")] == [2, 3, 1],
            "Editing a workflow offered a retry of its superseded revision or dispatched new work")
    checks.extend(["failed_command_line_and_original_log", "retry_same_attempt_without_replaying_prefix",
                   "edited_definition_preserves_failed_run"])


def exercise(binary, directory, checks):
    files = {False: directory / "portable.rmg-flow.json", True: directory / "portable.rmg-flow.zip"}
    sender = directory / "author's project"
    recipient = directory / "接收方项目"
    recipient.mkdir()
    with manager_cli(binary, directory / "first user") as cli:
        address = urlsplit(cli("ui", "--no-open")["url"])
        require(address.hostname == "127.0.0.1", "Unexpected manager address")
        token = parse_qs(address.fragment)["token"][0]
        request = Request(f"{address.scheme}://{address.netloc}/ui/api/workflows/authoring",
                          headers={"Authorization": "Bearer " + token})
        with urlopen(request, timeout=15) as response:
            handoff = json.load(response)["result"]
        require(Path(handoff["home"]).resolve() == (directory / "first user" / "state").resolve()
                and "workflow save" in Path(handoff["guide"]).read_text(encoding="utf-8"),
                "Workflow handoff points outside the expected manager or has no authoring guide")
        listed = subprocess.check_output([*handoff["argv"], "--home", handoff["home"], "--json", "workflow", "list"],
                                         env=subprocess_environment(independent=True), cwd=directory, timeout=30)
        require(json.loads(listed)["total"] == 0, "The delegated CLI opened the wrong library")
        checks.append("bundled_console_delegates_to_same_manager_and_readable_guide")
        export_workflow(cli, directory, sender, files, checks)
        places_share = export_places(cli, directory)
    sender.rename(directory / "unavailable sender project")

    with manager_cli(binary, directory / "second user") as cli:
        require(cli("workflow", "list")["total"] == 0, "Recipient library was not empty")
        template, bundled = [import_workflow(cli, files[mode], mode, checks) for mode in (False, True)]
        require(template["name"] != bundled["name"], "Import replaced an existing same-name workflow")
        require(cli("workflow", "runs")["total"] == 0 and not list(recipient.iterdir()), "Import caused side effects")
        edited = dict(bundled["definition"], description="Reviewed on the receiving manager")
        edit_file = directory / "reviewed-workflow.json"
        edit_file.write_text(json.dumps(edited, ensure_ascii=False), encoding="utf-8")
        receipt = cli("workflow", "save", "--id", bundled["id"], "--revision", bundled["revision"],
                      "--file", edit_file, "--request-id", "edit-imported")
        bundled = cli("workflow", "get", bundled["id"])
        require(bundled["id"] == receipt["id"] and bundled["definition"] == edited
                and bundled["revision"] == receipt["revision"] and not bundled["bindings"]
                and cli("workflow", "runs")["total"] == 0, "A definition edit must be shared without starting a run")
        checks.append("edit_imported_definition_without_running_or_losing_script")
        local_script = recipient / SCRIPT
        local_script.parent.mkdir()
        local_source = script_text("from-receiver")
        local_script.write_bytes(local_source.encode())
        for record in (template, bundled):
            bound = cli("workflow", "bind", record["id"], "--revision", record["revision"],
                        "--binding", f"project={recipient}")
            args = ["workflow", "run", record["id"], "--revision", bound["revision"], "--request-id", "launch"]
            started = cli(*args)
            status = cli("workflow", "status", started["id"], "--wait", "--wait-timeout", 40)
            require(status["state"] == "succeeded" and status["steps"][0]["state"] == "succeeded",
                    f"Workflow did not complete: {status.get('steps')}")
            recovered = cli("workflow", "request-get", record["id"], "--request-id", "launch")
            require(recovered["id"] == cli(*args)["id"] == started["id"], "Retried launch created another run")
        require((recipient / MARKER).read_text(encoding="utf-8").splitlines() == ["from-receiver", "from-package"],
                "Expected one run with the receiver script and one with the attached script")
        require(local_script.read_bytes() == local_source.encode(), "Bundled script overwrote the receiving project")
        require(cli("workflow", "runs")["total"] == 2, "Run history count mismatch")
        checks.extend(["run_template_with_recipient_script", "run_bundle_without_sender_project",
                       "recover_both_run_receipts_without_replay", "recipient_files_preserved"])
        run_places(cli, directory, places_share, checks)
        diagnose_build(cli, directory, checks)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--build-result", type=Path)
    source.add_argument("--executable", type=Path, help="Use a development entry point")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    build = {}
    if args.build_result:
        build = json.loads(args.build_result.read_text(encoding="utf-8"))
        directory = args.build_result.resolve().parent
        binary = directory / "onedir/rmg" / ("rmg.exe" if os.name == "nt" else "rmg")
        output = args.output or directory / "workflow-release-smoke-result.json"
    else:
        if not args.output:
            parser.error("--executable requires --output")
        binary, output = args.executable.resolve(), args.output
    started = time.monotonic()
    result = {"state": "failed", "checks": [], "artifact_sha256": build.get("sha256"),
              "platform": build.get("platform", os.name), "real_targets": False}
    try:
        version = subprocess.check_output([str(binary), "--version"], encoding="utf-8", timeout=20).strip()
        if build:
            require(version == "remote-mng " + build["version"], "Bundled CLI version mismatch")
        result["version"] = version.removeprefix("remote-mng ")
        with tempfile.TemporaryDirectory(prefix="rmg shared workflow ") as work:
            exercise(binary, Path(work).resolve(), result["checks"])
        result["state"] = "passed"
    finally:
        result["seconds"] = round(time.monotonic() - started, 2)
        output.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(output, result)
    print(json.dumps(result))


if __name__ == "__main__":
    main()

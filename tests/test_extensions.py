"""Extension packages and actions exercised through supported entry points."""

import json
import zipfile
from pathlib import Path

import pytest

from remote_mng.cli import main
from remote_mng.core import Manager
from remote_mng.errors import RemoteError


def invoke(capsys, home, *args, status=0):
    rc = main(["--home", str(home), "--json", "extension", *map(str, args)])
    captured = capsys.readouterr()
    assert rc == status, captured
    return json.loads(captured.out or captured.err)


def package(tmp_path, capsys, name="notes", runtime="python"):
    folder = tmp_path / name
    invoke(capsys, tmp_path / "home", "init", folder, "--runtime", runtime)
    return folder, invoke(capsys, tmp_path / "home", "build", folder)


def test_init_build_review_install_and_disable_without_launch(tmp_path, capsys):
    home = tmp_path / "home"
    folder, first = package(tmp_path, capsys)
    (folder / ".env").write_text("NEVER_SHIP=secret")
    (folder / "notes.log").write_text("private")
    second = invoke(capsys, home, "build", folder)
    assert second == first
    assert Path(first["path"]).is_file()
    with zipfile.ZipFile(first["path"]) as archive:
        assert set(archive.namelist()) == {"extension.yaml", "main.py", "rmg_sdk.py"}
    reviewed = invoke(capsys, home, "inspect", first["path"])
    assert reviewed["permissions"] == [] and reviewed["id"] == "notes"
    assert reviewed["sha256"] == first["sha256"]
    error = invoke(capsys, home, "install", first["path"], "--sha256", "a" * 64, status=1)
    assert error["error"]["code"] == "extension_integrity"
    receipt = invoke(capsys, home, "install", first["path"], "--sha256", first["sha256"])
    assert receipt["enabled"] and receipt["version"] == "1.0.0"
    assert not invoke(capsys, home, "disable", "notes")["enabled"]
    assert invoke(capsys, home, "enable", "notes")["enabled"]


def seed(tmp_path, name="notes", runtime="python", edit=None, grants=()):
    from remote_mng.extensions.packages import build
    from remote_mng.extensions.registry import Registry
    from remote_mng.extensions.scaffold import init
    path = tmp_path / name
    init(path, runtime)
    if edit:
        edit(path)
    info = build(path)
    return Registry(tmp_path / "home").install(info["path"], info["sha256"], grants)


async def invoke_action(manager, request="run-01", name="notes.echo", **extra):
    digest = manager.extensions.registry.entries()[name.split(".")[0]]["active"]["sha256"]
    receipt = await manager.dispatch("extension.run", {"action": name, "request_id": request,
                                                       "sha256": digest, **extra})
    while receipt["state"] == "running":
        receipt = await manager.dispatch("extension.get", {"request_id": request, "wait": 3})
    return receipt


@pytest.mark.parametrize("runtime", ["python", "node", "declarative"])
async def test_discover_execute_recover_and_disable_same_manager(tmp_path, runtime):
    import shutil
    if runtime == "node" and not shutil.which("node"):
        pytest.skip("Node.js is optional")
    from remote_mng.extensions.registry import Registry
    manager = Manager(tmp_path / "home")
    try:
        assert (await manager.dispatch("extension.list"))["extensions"] == []
        spec = seed(tmp_path, runtime=runtime)
        results = await manager.dispatch("extension.list")
        assert results["extensions"][0]["sha256"] == spec["sha256"]
        assert results["actions"][0]["action"] == "notes.echo"
        receipt = await invoke_action(manager)
        assert receipt["state"] == "succeeded", receipt
        assert receipt["output"]["message"] == "Hello"
        assert receipt["sha256"] == spec["sha256"]
        assert await invoke_action(manager, "run-02", input={"text": "你好"}) != receipt
        assert (await manager.dispatch("extension.get", {"request_id": "run-02"}))["output"]["message"] == "你好"
        Registry(manager.config.home).change("notes", "disable")
        with pytest.raises(RemoteError) as exc:
            await invoke_action(manager, "disabled")
        assert exc.value.code == "extension_disabled"
        assert await invoke_action(manager) == receipt
        with pytest.raises(RemoteError) as exc:
            await invoke_action(manager, input={"text": "changed"})
        assert exc.value.code == "request_conflict"
        assert "business_input" not in exc.value.details
    finally:
        await manager.close()
    restored = Manager(tmp_path / "home")
    try:
        assert await invoke_action(restored) == receipt
    finally:
        await restored.close()


@pytest.mark.parametrize("bad", [
    "apiVersion: 2", "apiVersion: true", "apiVersion: 1\napiVersion: 1",
    "apiVersion: 1\nanchors: &one [*one]", "apiVersion: 1\nfiles: [../outside]",
    "apiVersion: 1\nfiles: [a:stream]", "apiVersion: 1\ndebug: true",
])
def test_invalid_manifest_rejected(tmp_path, bad):
    from remote_mng.extensions.scaffold import init
    from remote_mng.extensions.packages import build
    init(tmp_path, "declarative", "notes")
    manifest = tmp_path / "extension.yaml"
    manifest.write_text(manifest.read_text().replace("apiVersion: 1", bad))
    with pytest.raises(RemoteError):
        build(tmp_path)


def test_package_conflicts_permissions_tamper_and_rollback(tmp_path):
    from remote_mng.extensions.packages import build
    from remote_mng.extensions.registry import Registry
    original = seed(tmp_path)
    registry = Registry(tmp_path / "home")
    path = tmp_path / "notes" / "extension.yaml"
    path.write_text(path.read_text().replace("1.0.0", "1.1.0").replace(
        "    input:", "    permissions: [target.read]\n    input:"))
    updated = build(path.parent)
    with pytest.raises(RemoteError) as exc:
        registry.install(updated["path"], updated["sha256"], [])
    assert exc.value.code == "extension_permission"
    assert registry.change("notes", "enable") == original
    registry.install(updated["path"], updated["sha256"], ["target.read"])
    assert registry.change("notes", "rollback") == original
    (registry.root / "packages" / (updated["sha256"] + ".rmgx")).write_bytes(b"corrupt")
    with pytest.raises(RemoteError) as exc:
        registry.change("notes", "rollback")
    assert exc.value.code == "extension_integrity"
    assert registry.change("notes", "enable") == original


@pytest.mark.parametrize("runtime", ["python", "declarative"])
def test_develop_and_test_without_installing(tmp_path, capsys, runtime):
    root, home = tmp_path / "notes", tmp_path / "home"
    invoke(capsys, home, "init", root, "--runtime", runtime)
    assert invoke(capsys, home, "dev", root, "--input", '{"text":"张三"}')["output"] == {"message": "张三"}
    (root / "extension-tests.json").write_text(json.dumps([
        {"input": {"text": "ok"}, "expected": {"message": "ok"}},
        {"input": {}, "expected": {"message": "Hello"}},
    ]))
    assert invoke(capsys, home, "test", root)["passed"] == 2
    (root / "extension-tests.json").write_text('[{"expected":{"message":"wrong"}}]')
    assert invoke(capsys, home, "test", root, status=1)["state"] == "failed"
    assert not home.exists()


@pytest.mark.parametrize("compact", [True, False])
async def test_agent_actions_use_exactly_the_same_receipt(tmp_path, monkeypatch, compact):
    from remote_mng import cli, mcp_server
    seed(tmp_path)
    home = tmp_path / "home"
    manager = Manager(home)

    async def call(self, method, params=None):
        return await manager.dispatch(method, params)

    monkeypatch.setattr(cli.Client, "call", call)
    try:
        server = mcp_server.create_server(home, compact=compact)

        async def invoke_mcp(tool, **args):
            result = await server.call_tool(tool, args)
            return json.loads(result.content[0].text)

        names = {item.name for item in await server.list_tools()}
        assert "extension_install" not in names
        spec = (await invoke_mcp("extension_list"))["actions"][0]
        args = cli.build_parser().parse_args([
            "--home", str(home), "extension", "run", spec["action"], "--request-id", "demo",
            "--sha256", spec["sha256"], "--input", '{"text":"hello"}'])
        receipt = await cli.dispatch(args)
        assert receipt["state"] == "succeeded"
        assert await invoke_mcp("extension_get", request_id="demo") == receipt
        run = await invoke_mcp("extension_run", request_id="mcp", action=spec["action"], input={}, sha256=spec["sha256"])
        assert run["request_id"] == "mcp"
        assert (await invoke_mcp("extension_get", request_id="mcp", wait=3))["output"]["message"] == "Hello"
    finally:
        await manager.close()


async def test_workflow_pins_reviewed_action_and_delivers_events_once(tmp_path):
    import asyncio
    from test_workflow_runner import definition, step, wait_run
    from remote_mng.extensions.registry import Registry
    from remote_mng.extensions.packages import build

    def events(folder):
        path = folder / "extension.yaml"
        path.write_text(path.read_text().replace("    input:", "    events: [workflow.finished]\n    input:"))

    manager = Manager(tmp_path / "home")
    try:
        spec = seed(tmp_path, runtime="declarative", edit=events, grants=["event.workflow.finished"])
        doc = {**definition(step("review", "extension", capability="notes.echo", input={"text": "审核"})),
               "version": 2}
        saved = await manager.dispatch("workflow.save", {"definition": doc})
        binding = {k: saved[k] for k in ("id", "revision")}
        preview = await manager.dispatch("workflow.preflight", binding)
        assert preview["steps"][0]["extension"]["sha256"] == spec["sha256"]
        path = tmp_path / "notes" / "extension.yaml"
        path.write_text(path.read_text().replace("1.0.0", "1.1.0"))
        newer = build(path.parent)
        Registry(manager.config.home).install(newer["path"], newer["sha256"], newer["permissions"])
        with pytest.raises(RemoteError) as exc:
            await manager.dispatch("workflow.run", {**binding, "request_id": "old-token",
                                                   "review_token": preview["review_token"]})
        assert exc.value.code == "workflow_review_changed"
        preview = await manager.dispatch("workflow.preflight", binding)
        run = await manager.dispatch("workflow.run", {**binding, "request_id": "fresh-token",
                                                     "review_token": preview["review_token"]})
        result = await wait_run(manager.workflows.runner, run["id"])
        assert result["state"] == "succeeded", result
        evidence = result["steps"][0]["evidence"]
        assert evidence["extension_sha256"] == newer["sha256"]
        request = evidence["extension_request_id"]
        original = await manager.dispatch("extension.get", {"request_id": request})
        assert original["output"] == {"message": "审核"}
        async with asyncio.timeout(4):
            while True:
                history = (await manager.dispatch("extension.history"))["runs"]
                if len(history) == 2 and history[0]["state"] == "succeeded":
                    break
                await asyncio.sleep(.02)
        assert history[0]["event"] == {"type": "workflow.finished", "id": run["id"], "state": "succeeded"}
    finally:
        await manager.close()


def _program(code, *, permissions=(), timeout=3):
    def edit(folder):
        path = folder / "extension.yaml"
        manifest = path.read_text().replace("entry: main.py}", f"entry: main.py, timeout: {timeout}}}")
        if permissions:
            manifest = manifest.replace("    input:", f"    permissions: [{', '.join(permissions)}]\n    input:")
        path.write_text(manifest)
        (folder / "main.py").write_text("from rmg_sdk import serve\n" + code + "\nserve(run)\n")
    return edit


async def test_worker_reused_env_isolated_and_faults_are_contained(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_MARKER", "must-not-escape")
    code = '''import os, sys, time
counter = 0
def run(action, data, ctx):
    global counter
    counter += 1
    choice = data["text"]
    if choice == "crash":
        sys.stderr.write("must-not-escape")
        os._exit(3)
    if choice == "private":
        ctx.read("session.output.read")
    if choice == "invalid":
        return {"message": 1, "password": "must-not-escape"}
    if choice == "flood":
        print("Z" * 600000, flush=True)
    if choice == "hang":
        ctx.progress(10, "working")
        time.sleep(45)
    return {"message": str(counter) + ":" + os.getenv("SECRET_MARKER", "safe")}
'''
    seed(tmp_path, edit=_program(code, timeout=2))
    manager = Manager(tmp_path / "home")
    try:
        for index in (1, 2):
            reply = await invoke_action(manager, str(index))
            assert reply["output"] == {"message": f"{index}:safe"}
        for value, state in (("private", "failed"), ("invalid", "failed"), ("crash", "unknown"),
                             ("flood", "unknown"), ("hang", "unknown")):
            reply = await invoke_action(manager, value, input={"text": value})
            assert reply["state"] == state, reply
            assert "must-not-escape" not in str(reply)
            if value == "private":
                assert reply["error"]["code"] == "extension_permission"
            if value == "hang":
                assert reply["error"]["code"] == "extension_timeout"
        assert (await invoke_action(manager, "again"))["output"]["message"] == "1:safe"
        assert not (await manager.dispatch("target.list"))
    finally:
        await manager.close()


async def test_observe_progress_cancel_and_shutdown(tmp_path):
    import asyncio
    spec = seed(tmp_path, edit=_program('''import time
def run(action, data, ctx):
    ctx.progress(42, "working")
    time.sleep(30)
'''))
    manager = Manager(tmp_path / "home")
    try:
        for request in ("cancel", "shutdown"):
            params = {"action": "notes.echo", "request_id": request, "sha256": spec["sha256"]}
            await manager.dispatch("extension.run", params)
            async with asyncio.timeout(4):
                while True:
                    status = await manager.dispatch("extension.get", {"request_id": request})
                    if status["progress"] == 42:
                        break
                    await asyncio.sleep(.01)
            assert not manager.update_readiness()["ready"]
            if request == "cancel":
                result = await manager.dispatch("extension.cancel", {"request_id": request})
                assert result["state"] == "cancelled"
                assert await manager.dispatch("extension.run", params) == result
    finally:
        await manager.close()


async def test_context_rejects_stale_devices_and_filters_sensitive_fields(tmp_path):
    code = '''def run(action, data, ctx):
    info = ctx.read("target.read")
    assert sorted(info) == ["encoding", "host", "name", "port", "protocol", "shell"]
    return {"message": info["host"]}
'''
    seed(tmp_path, edit=_program(code, permissions=["target.read"]), grants=["target.read"])
    manager = Manager(tmp_path / "home")
    try:
        manager.config.put("lab", {"host": "localhost", "username": "tester", "shell": "posix",
                                   "password_env": "LAB_PASSWORD", "allowed_actions": []})
        scope = {"target": "lab", **manager.target_check_binding("lab")}
        receipt = await invoke_action(manager, context=scope)
        assert receipt["output"] == {"message": "localhost"}
        manager.config.put("lab", {"host": "other.invalid"})
        with pytest.raises(RemoteError) as exc:
            await invoke_action(manager, "stale", context=scope)
        assert exc.value.code == "target_binding_changed"
        assert await invoke_action(manager, context=scope) == receipt
    finally:
        await manager.close()


async def test_settings_are_approved_local_data_and_adapter_never_writes(tmp_path):
    from remote_mng.extensions.registry import Registry
    from remote_mng.extensions.packages import build
    from remote_mng.extensions.scaffold import init
    registry = Registry(tmp_path / "home")
    path = tmp_path / "lab"
    init(path, "declarative", template="adapter")
    doc = path / "extension.yaml"
    doc.write_text(doc.read_text().replace(
        "capabilities:", "settings:\n  type: object\n  properties:\n    base: {type: string}\ncapabilities:"
    ).replace("    input:", "    permissions: [settings.read]\n    input:").replace(
        "$input.address", "$read[settings.read].base"))
    info = build(path)
    registry.install(info["path"], info["sha256"], ["settings.read"])
    registry.configure("lab", {"base": "example.invalid"})
    with pytest.raises(RemoteError):
        registry.configure("lab", {"password": "bad"})
    manager = Manager(tmp_path / "home")
    try:
        receipt = await invoke_action(manager, name="lab.resolve")
        assert receipt["output"] == {"host": "example.invalid", "port": 22, "protocol": "ssh"}
        assert await manager.dispatch("target.list") == []
        with pytest.raises(RemoteError) as exc:
            await manager.dispatch("extension.install", {"package": str(path)})
        assert exc.value.code == "unknown_method"
    finally:
        await manager.close()


async def test_dashboard_uses_approved_actions_and_shared_receipts(tmp_path):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from remote_mng.dashboard import install_dashboard
    from test_console_api import TOKEN, headers

    manager = Manager(tmp_path / "home")
    app = web.Application()
    install_dashboard(app, manager, TOKEN, lambda: {})
    try:
        async with TestClient(TestServer(app, host="127.0.0.1")) as client:
            prefix = "/ui/api/extensions/"
            assert (await client.post(prefix + "list", json={})).status in (401, 403)
            before = await client.get("/ui/api/overview?scope=workspace", headers=headers(client))
            assert "extension_revision" not in (await before.json())["result"]
            spec = seed(tmp_path, runtime="declarative")
            after = await client.get("/ui/api/overview?scope=workspace", headers=headers(client))
            assert (await after.json())["result"]["extension_revision"]

            async def post(action, params):
                response = await client.post(prefix + action, json=params, headers=headers(client))
                return (await response.json())["result"]

            assert (await post("list", {}))["actions"][0]["action"] == "notes.echo"
            params = {"action": "notes.echo", "input": {"text": "<img onerror=bad>"}, "request_id": "web",
                      "sha256": spec["sha256"]}
            assert (await post("run", params))["request_id"] == "web"
            result = await post("get", {"request_id": "web", "wait": 3})
            assert result["actor"]["kind"] == "console"
            assert result == await manager.dispatch("extension.get", {"request_id": "web"})
            assert (await client.post(prefix + "install", json={}, headers=headers(client))).status == 404
            assert (await client.post(prefix + "run", json={**params, "method": "session.write"},
                                      headers=headers(client))).status >= 400
    finally:
        await manager.close()


def test_generated_transport_template_has_a_local_duplex_test(tmp_path, capsys):
    folder = tmp_path / "route-probe"
    invoke(capsys, tmp_path / "state", "init", folder, "--template", "transport")
    report = invoke(capsys, tmp_path / "state", "test", folder)
    assert report["passed"] == 1 and not report["failures"]
    assert not (tmp_path / "state").exists()


@pytest.mark.asyncio
async def test_disable_during_a_read_withdraws_access(tmp_path):
    import asyncio
    from remote_mng.extensions.scaffold import init
    from remote_mng.extensions.packages import build
    from remote_mng.extensions.registry import Registry

    folder = tmp_path / "slow-note"
    init(folder, "python")
    target = folder / "extension.yaml"
    target.write_text(target.read_text().replace("    input:", "    permissions: [settings.read]\n    input:"))
    (folder / "main.py").write_text("""from rmg_sdk import serve
import time


def inspect(action, data, ctx):
    ctx.progress(42)
    time.sleep(0.45)
    ctx.read("settings.read")
    return {"message": "received private settings"}


serve(inspect)
""")
    package = build(folder)
    home = tmp_path / "state"
    registry = Registry(home)
    registry.install(package["path"], package["sha256"], ["settings.read"])
    manager = Manager(home)
    try:
        request = {"request_id": "slow-operation"}
        await manager.dispatch("extension.run", {"action": "slow-note.echo", "sha256": package["sha256"], **request})
        async with asyncio.timeout(10):
            while (await manager.dispatch("extension.get", request))["progress"] != 42:
                await asyncio.sleep(0.01)
        registry.change("slow-note", "disable")
        receipt = await manager.dispatch("extension.get", {**request, "wait": 10})
        assert receipt["state"] == "failed" and receipt["error"]["code"] == "extension_disabled"
        assert "output" not in receipt
    finally:
        await manager.close()


async def test_seal_event_keeps_actual_task_outcome_and_is_not_replayed(tmp_path):
    import asyncio

    def observe(folder):
        path = folder / "extension.yaml"
        path.write_text(path.read_text().replace("    input:", "    events: [task.sealed]\n    input:"))

    seed(tmp_path, runtime="declarative", edit=observe, grants=["event.task.sealed"])
    manager = Manager(tmp_path / "home")
    try:
        manager.config.put("loop", {"host": "127.0.0.1", "protocol": "ssh"})
        manager.taskbook.create("example", "Empty", "loop")
        for _ in range(2):
            result = await manager.dispatch("task.seal", {"id": "example"})
            assert result["state"] == "needs_attention"
        async with asyncio.timeout(5):
            while not (runs := (await manager.dispatch("extension.history"))["runs"]):
                await asyncio.sleep(0.01)
        assert len(runs) == 1
        assert runs[0]["event"] == {"type": "task.sealed", "id": "example", "state": "needs_attention"}
    finally:
        await manager.close()


def test_bundled_package_does_not_hide_local_disable_or_overwrite_local_data(tmp_path, monkeypatch):
    from remote_mng.extensions import registry
    from remote_mng.extensions.packages import build

    original = seed(tmp_path, runtime="declarative")
    folder = tmp_path / "notes"
    spec = folder / "extension.yaml"
    spec.write_text(spec.read_text().replace("1.0.0", "1.2.0"))
    newer = build(folder)
    installed = registry.Registry(tmp_path / "home")
    from shutil import copyfile
    import sys
    image = tmp_path / "runtime"
    packages = image / "extensions/packages"
    packages.mkdir(parents=True)
    copyfile(newer["path"], packages / (newer["sha256"] + ".rmgx"))
    with monkeypatch.context() as bundle:
        bundle.setattr(sys, "executable", str(image / "rmg"))
        bundle.setattr(registry, "DISTRIBUTION", {"extensions": [newer]})
        assert installed.entries()["notes"]["active"]["sha256"] == newer["sha256"]
        installed.change("notes", "disable")
        assert installed.entries()["notes"]["enabled"] is False
    assert installed.entries()["notes"]["active"]["sha256"] == original["sha256"]
    assert installed.entries()["notes"]["enabled"] is False
    assert installed.change("notes", "enable")["version"] == original["version"]


async def test_discovery_reuses_metadata_but_execution_checks_bytes_again(tmp_path, monkeypatch):
    from remote_mng.extensions.workflow import preview

    spec = seed(tmp_path, runtime="declarative")
    manager = Manager(tmp_path / "home")
    path = tmp_path / "home/extensions/packages" / (spec["sha256"] + ".rmgx")
    try:
        catalog = await manager.dispatch("extension.list")
        catalog["actions"][0]["input"]["type"] = "changed"
        original = Path.open
        reads = []

        def opened(file, *args, **kwargs):
            if file == path:
                reads.append(file)
            return original(file, *args, **kwargs)

        with monkeypatch.context() as context:
            context.setattr(Path, "open", opened)
            actual = await manager.dispatch("extension.list")
            assert actual["actions"][0]["input"]["type"] == "object"
            planned = preview(manager, {"capability": "notes.echo"})
            assert planned["sha256"] == spec["sha256"]
            assert planned["input"] == {"text": "Hello"}
            assert not reads
            assert (await invoke_action(manager))["state"] == "succeeded"
            assert reads
        path.write_bytes(b"damaged")
        failed = await manager.dispatch("extension.list")
        assert not failed["actions"]
        assert failed["extensions"][0]["error"]["code"] == "extension_integrity"
        with pytest.raises(RemoteError) as changed:
            await invoke_action(manager, request="after-tamper")
        assert changed.value.code == "extension_integrity"
        assert changed.value.details["business_input"] == "not_sent"
    finally:
        await manager.close()


def test_retired_builtin_remembers_local_disable_and_settings_across_standalone_install(tmp_path, monkeypatch):
    import sys
    from shutil import copyfile
    from remote_mng.extensions import registry
    from remote_mng.extensions.packages import build
    from remote_mng.extensions.scaffold import init

    path = tmp_path / "notes"
    init(path, "declarative")
    manifest = path / "extension.yaml"
    manifest.write_text(manifest.read_text().replace(
        "capabilities:", "settings:\n  type: object\n  properties:\n    tag: {type: string}\ncapabilities:"))
    bundled = build(path)
    packages = tmp_path / "image/extensions/packages"
    packages.mkdir(parents=True)
    copyfile(bundled["path"], packages / (bundled["sha256"] + ".rmgx"))
    monkeypatch.setattr(sys, "executable", str(tmp_path / "image/rmg"))
    monkeypatch.setattr(registry, "DISTRIBUTION", {"extensions": [bundled]})
    reg = registry.Registry(tmp_path / "home")
    reg.configure("notes", {"tag": "kept"})
    reg.change("notes", "disable")
    with monkeypatch.context() as retired:
        retired.setattr(registry, "DISTRIBUTION", {"extensions": []})
        assert reg.entries() == {}
        manifest.write_text(manifest.read_text().replace("1.0.0", "2.0.0"))
        local = build(path)
        assert not reg.install(local["path"], local["sha256"], [])["enabled"]
        reg.configure("notes", {"tag": "local"})
        assert reg.entries()["notes"]["active"]["settings"] == {"tag": "local"}
    restored = reg.entries()["notes"]
    assert restored["bundled"] and not restored["enabled"]
    assert restored["active"]["settings"] == {"tag": "kept"}


async def test_action_requires_the_digest_reviewed_during_discovery(tmp_path):
    original = seed(tmp_path, runtime="declarative")
    manager = Manager(tmp_path / "home")
    try:
        request = {"request_id": "reviewed", "action": "notes.echo"}
        with pytest.raises(RemoteError) as missing:
            await manager.dispatch("extension.run", request)
        assert missing.value.code == "invalid_params"
        with pytest.raises(RemoteError) as stale:
            await manager.dispatch("extension.run", {**request, "sha256": "0" * 64})
        assert stale.value.code == "extension_changed"
        assert not (await manager.dispatch("extension.history"))["runs"]
        await manager.dispatch("extension.run", {**request, "sha256": original["sha256"]})
        result = await manager.dispatch("extension.get", {"request_id": "reviewed", "wait": 3})
        assert result["state"] == "succeeded"
    finally:
        await manager.close()


async def test_missing_node_is_reported_before_dispatch_without_using_the_working_directory(tmp_path, monkeypatch):
    import os
    from remote_mng.extensions.workflow import preview

    seed(tmp_path, runtime="node")
    manager = Manager(tmp_path / "home")
    try:
        fake = tmp_path / ("node.exe" if os.name == "nt" else "node")
        fake.write_bytes(b"not a real interpreter")
        fake.chmod(0o755)
        with monkeypatch.context() as patch:
            patch.chdir(tmp_path)
            patch.setenv("PATH", ".")
            catalog = await manager.dispatch("extension.list")
            assert not catalog["actions"]
            assert catalog["extensions"][0]["error"]["code"] == "extension_runtime_missing"
            with pytest.raises(RemoteError) as missing:
                preview(manager, {"capability": "notes.echo"})
            assert missing.value.code == "extension_runtime_missing"
            with pytest.raises(RemoteError) as rejected:
                await invoke_action(manager, "unavailable")
            assert rejected.value.code == "extension_runtime_missing"
            assert rejected.value.details["business_input"] == "not_sent"
            assert not (await manager.dispatch("extension.history"))["runs"]
    finally:
        await manager.close()


async def test_concurrent_package_failure_recovers_already_accepted_receipt(tmp_path, monkeypatch):
    import asyncio
    import threading
    from remote_mng.extensions import host

    seed(tmp_path, runtime="declarative")
    manager = Manager(tmp_path / "home")
    resolve = host.resolve
    busy, resume = threading.Event(), threading.Event()

    def blocked(*args, **kwargs):
        if busy.is_set():
            return resolve(*args, **kwargs)
        busy.set()
        assert resume.wait(10)
        raise RemoteError("extension_integrity", "Package changed during review")

    monkeypatch.setattr(host, "resolve", blocked)
    first = asyncio.create_task(invoke_action(manager))
    try:
        assert await asyncio.to_thread(busy.wait, 5)
        accepted = await invoke_action(manager)
        resume.set()
        assert accepted["state"] == "succeeded"
        assert await first == accepted
        assert len((await manager.dispatch("extension.history"))["runs"]) == 1
    finally:
        resume.set()
        await asyncio.gather(first, return_exceptions=True)
        await manager.close()


def test_piped_utf8_input_independent_of_windows_codepage(monkeypatch):
    import io
    from remote_mng.extensions.cli import _json
    from remote_mng.cli import _read_text

    data = {"expected": "样机-123", "actual": "样机-124"}
    raw = json.dumps(data, ensure_ascii=False).encode("utf-8")

    def pipe(content):
        monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(content), encoding="gbk"))

    pipe(raw)
    assert _json("-") == data
    pipe(raw)
    assert _read_text("-") == raw.decode("utf-8")


@pytest.mark.parametrize("from_file", [True, False])
def test_oversized_extension_input_rejected_before_json_decoding(from_file, tmp_path, monkeypatch):
    import io
    from remote_mng.extensions.cli import _json
    from remote_mng.extensions.protocol import MAX_MESSAGE

    raw = b"{}" + b" " * MAX_MESSAGE
    path = tmp_path / "args.json"
    path.write_bytes(raw)
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(raw)))
    with pytest.raises(RemoteError, match="size limit"):
        _json("@" + str(path) if from_file else "-")


def test_waiting_after_acceptance_never_reports_the_original_action_as_unsent(tmp_path, monkeypatch, capsys):
    calls = []

    async def call(self, method, params):
        calls.append(method)
        if method == "extension.run":
            return {"state": "running", "request_id": params["request_id"]}
        raise RemoteError("daemon_unreachable", "Read unavailable", {"stage": "startup", "business_input": "not_sent"})

    monkeypatch.setattr("remote_mng.client.Client.call", call)
    result = invoke(capsys, tmp_path, "run", "notes.echo", "--request-id", "accepted",
                    "--sha256", "a" * 64, status=1)
    error = result["error"]
    assert error["code"] == "daemon_unreachable"
    assert "business_input" not in error["details"]
    assert error["details"]["request_id"] == "accepted" and error["details"]["outcome"] == "unknown"
    assert calls == ["extension.run", "extension.get"]


def test_editor_submission_after_manager_exit_is_provably_unsent(tmp_path, capsys):
    home = tmp_path / "editor"
    rc = main(["--home", str(home), "--json", "--no-autostart", "extension", "run", "sample.read",
               "--sha256", "a" * 64, "--no-wait", "--request-id", "editor-after-exit"])
    captured = capsys.readouterr()
    error = json.loads(captured.out or captured.err)["error"]
    assert rc and error["code"] == "daemon_not_running"
    assert error["details"]["business_input"] == "not_sent"
    assert error["details"]["request_id"] == "editor-after-exit"
    assert not (home / "runtime" / "server.json").exists()

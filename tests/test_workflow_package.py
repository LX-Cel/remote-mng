import base64
import asyncio
from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import stat
from zipfile import ZipFile, ZipInfo

import pytest

from remote_mng.core import Manager
from remote_mng.errors import RemoteError
from remote_mng.workflow_definition import validate_definition
from remote_mng.workflow_library import WorkflowLibrary
from remote_mng.workflow_package import MAX_PACKAGE, MAX_SCRIPT, parse_definition_json, read_project_script


@pytest.fixture
def document():
    return {"format": "remote-mng.workflow", "version": 1, "name": "构建并交接", "description": "使用项目工具",
            "roles": [{"key": "project", "kind": "workspace", "label": "项目目录"},
                      {"key": "board", "kind": "device", "label": "开发板"}],
            "requires": ["scripts/build.py", "scripts/check.py"],
            "steps": [
                {"id": "build", "label": "编译出包", "kind": "local", "role": "project",
                 "script": "scripts/build.py", "artifact": "dist/pkg.dat", "when": "success", "needs": []},
                {"id": "upload", "label": "上传", "kind": "transfer", "role": "board",
                 "workspace": "project", "source": "{{steps.build.output}}", "destination": "/tmp/pkg.dat",
                 "when": "success", "needs": ["build"]},
                {"id": "check", "label": "验证", "kind": "remote", "role": "board", "workspace": "project",
                 "script": "scripts/check.py", "when": "success", "needs": ["upload"]},
            ]}


@pytest.fixture
def sender(tmp_path, document):
    lib = WorkflowLibrary(tmp_path / "sender")
    project = tmp_path / "author's project 中文"
    (project / "scripts").mkdir(parents=True)
    (project / "scripts" / "build.py").write_bytes(b"print('build')\r\n")
    (project / "scripts" / "check.py").write_text("print('verify')\n", encoding="utf-8")
    saved = lib.save(document, request_id="original")
    bound = lib.bind(saved["id"], {"project": str(project), "board": "authors-device"}, saved["revision"],
                     target_generations={"board": "gen1"})
    return lib, bound, project


@pytest.mark.parametrize("scripts", [[], ["scripts/build.py"], ["scripts/build.py", "scripts/check.py"]])
def test_share_across_two_projects(sender, tmp_path, document, scripts):
    lib, original, project = sender
    package = lib.export(original["id"], scripts, revision=original["revision"])
    raw = base64.b64decode(package["content_b64"])
    assert package["name"].endswith(".rmg-flow.zip" if scripts else ".rmg-flow.json")
    assert package["size"] == len(raw) and package["sha256"] == hashlib.sha256(raw).hexdigest()
    assert b"authors-device" not in raw and str(project).encode() not in raw and b"gen1" not in raw
    rec = WorkflowLibrary(tmp_path / "receiver")
    assert rec.list()["total"] == 0
    p = rec.preview_import(package["content_b64"])
    assert p["definition"] == document and p["sha256"] == package["sha256"]
    assert set(p["missing"]) == set(document["requires"]) - set(scripts)
    assert {s["path"] for s in p["scripts"]} == set(scripts)
    assert rec.list()["total"] == 0
    accepted = rec.import_copy(package["content_b64"], p["sha256"], "receive")
    assert accepted["bindings"] == accepted["binding_generations"] == {}
    assert accepted["name"] == document["name"] and accepted["id"] != original["id"]
    assert rec.import_copy(package["content_b64"], p["sha256"], "receive")["id"] == accepted["id"]
    other_project = tmp_path / "recipient project"
    other_project.mkdir()
    binding = rec.bind(accepted["id"], {"project": str(other_project)}, accepted["revision"])
    assert not any(other_project.iterdir())  # No import writes into the bound project.
    contents = rec.attachments(accepted["id"], binding["revision"])
    if scripts:
        assert contents["scripts/build.py"] == "print('build')\r\n"
        (other_project / "scripts").mkdir()
        (other_project / "scripts" / "build.py").write_text("different local script")
        repacked = rec.export(accepted["id"], scripts=["scripts/build.py"])
        assert repacked["scripts"][0]["source"] == "attachment"
        assert rec.preview_import(repacked["content_b64"])["scripts"][0]["content"] == contents["scripts/build.py"]
        stripped = rec.export(accepted["id"])
        assert rec.preview_import(stripped["content_b64"])["missing"] == document["requires"]
    else:
        assert contents == {}
    third = rec.import_copy(package["content_b64"], p["sha256"], "another")
    assert third["name"].endswith("（副本）") and third["bindings"] == {}


def test_concurrent_import_is_idempotent(sender, tmp_path):
    lib, record, _ = sender
    p = lib.export(record["id"], ["scripts/build.py"])
    receiver = WorkflowLibrary(tmp_path / "second")
    def run(request):
        return receiver.import_copy(p["content_b64"], p["sha256"], request)
    with ThreadPoolExecutor(5) as pool:
        same = list(pool.map(run, ["same"] * 7))
        other = list(pool.map(run, [f"new-{n}" for n in range(4)]))
    assert len({r["id"] for r in same}) == 1 and sum(bool(r.get("duplicate")) for r in same) == 6
    assert len({r["name"] for r in other}) == 4
    assert receiver.list(limit=2, offset=1)["total"] == 5
    assert len(receiver.list(limit=2, offset=1)["workflows"]) == 2


def test_review_digest_and_private_binding_revision(sender, tmp_path, document):
    lib, record, _ = sender
    p = lib.export(record["id"])
    with pytest.raises(RemoteError, match="预览"):
        lib.import_copy(p["content_b64"], "wrong", "new")
    with pytest.raises(RemoteError, match="修改"):
        lib.save(document, record["id"], record["revision"] - 1)
    with pytest.raises(RemoteError, match="修改"):
        lib.export(record["id"], ["scripts/build.py"], revision=0)
    assert lib.save(document, request_id="original")["request_revision"] == 1
    modified = {**document, "name": "新名称"}
    with pytest.raises(RemoteError, match="请求"):
        lib.save(modified, request_id="original")
    result = lib.save(modified, record["id"], record["revision"], request_id="edit")
    assert result["revision"] == record["revision"] + 1
    assert result["binding_generations"] == {"board":"gen1"}
    with pytest.raises(RemoteError):
        lib.attachments(record["id"], record["revision"])
    stable = lib.bind(record["id"], record["bindings"], result["revision"], target_generations={"board":"gen1"})
    assert stable["revision"] == result["revision"]


def test_multi_workspace_requires_unambiguous_selection(sender, document, tmp_path):
    lib, record, project = sender
    other = tmp_path / "project2"
    (other / "scripts").mkdir(parents=True)
    (other / "scripts" / "check.py").write_text("# second project", encoding="utf-8")
    (other / "scripts" / "build.py").write_text("# wrong build", encoding="utf-8")
    document["roles"].append({"key":"other", "kind":"workspace", "label":"另一个项目"})
    document["steps"][2]["workspace"] = "other"
    document["requires"].append("scripts/extra.py")
    saved = lib.save(document, record["id"], record["revision"])
    record = lib.bind(record["id"], {"project": str(project), "other":str(other)}, saved["revision"])
    for fallback in (None, "project", "other"):
        result = lib.export(record["id"], ["scripts/build.py", "scripts/check.py"], fallback)
        assert [s["workspace_role"] for s in result["scripts"]] == ["project", "other"]
        assert {s["path"]: s["content"] for s in lib.preview_import(result["content_b64"])["scripts"]} == {
            "scripts/build.py": "print('build')\r\n", "scripts/check.py": "# second project"}
    with pytest.raises(RemoteError, match="项目目录"):
        lib.export(record["id"], ["scripts/extra.py"])
    (other / "scripts/extra.py").write_text("# extra", encoding="utf-8")
    assert lib.export(record["id"], ["scripts/extra.py"])["scripts"][0]["workspace_role"] == "other"
    assert lib.export(record["id"], ["scripts/extra.py"], "other")["scripts"][0]["workspace_role"] == "other"
    (project / "scripts/extra.py").write_text("# different", encoding="utf-8")
    with pytest.raises(RemoteError, match="多个已绑定项目"):
        lib.export(record["id"], ["scripts/extra.py"])
    assert lib.export(record["id"], ["scripts/extra.py"], "other")["scripts"][0]["workspace_role"] == "other"
    document["steps"][1].update(source="scripts/extra.py", workspace="other")
    record = lib.save(document, record["id"], record["revision"])
    assert lib.export(record["id"], ["scripts/extra.py"])["scripts"][0]["workspace_role"] == "other"
    document["steps"][2]["script"] = "scripts/build.py"
    record = lib.save(document, record["id"], record["revision"])
    with pytest.raises(RemoteError, match="同名"):
        lib.export(record["id"], ["scripts/build.py"], "other")


async def test_template_only_reads_support_file_from_receivers_other_project(tmp_path):
    project_role = {"key": "main", "kind": "workspace", "label": "主要项目"}
    doc = {"format": "remote-mng.workflow", "version": 1, "name": "拆分的代码库", "description": "",
           "roles": [project_role, {**project_role, "key": "lib", "label": "库项目"}],
           "requires": ["tools/run.py", "tools/common.py"],
           "steps": [{"id": "call", "label": "调用函数", "kind": "local", "role": "main",
                      "script": "tools/run.py", "needs": [], "when": "success"}]}
    author = WorkflowLibrary(tmp_path / "author")
    shared = author.export(author.save(doc)["id"])
    assert not shared["scripts"]
    receiver = Manager(tmp_path / "recipient")
    try:
        service = receiver.workflows
        rec = await service.call("import", {"content_b64": shared["content_b64"], "sha256": shared["sha256"],
                                            "request_id": "import"})
        assert rec["bindings"] == {}
        main, lib = tmp_path / "app", tmp_path / "lib"
        for root in (main, lib):
            (root / "tools").mkdir(parents=True)
        (main / "tools/run.py").write_text("from common import value\nprint(value)", encoding="utf-8")
        (lib / "tools/common.py").write_text("value = 'secondary repo'", encoding="utf-8")
        bound = await service.call("bind", {"id": rec["id"], "revision": rec["revision"],
                                            "bindings": {"main": str(main), "lib": str(lib)}})
        run = await service.call("run", {"id": rec["id"], "revision": bound["revision"], "request_id": "once"})
        async with asyncio.timeout(10):
            while run["state"] == "running":
                await asyncio.sleep(.03)
                run = await service.call("status", {"run_id": run["id"]})
        assert run["state"] == "succeeded" and run["steps"][0]["output"] == "secondary repo", run
        assert not (main / "tools/common.py").exists()
    finally:
        await receiver.close()


def test_unreadable_or_linked_candidate_never_silently_loses_to_other_project(sender, document, tmp_path, monkeypatch):
    lib, record, project = sender
    other = tmp_path / "other"
    other.mkdir()
    document["roles"].append({"key": "other", "kind": "workspace", "label": "其他"})
    document["requires"].append("util.py")
    updated = lib.save(document, record["id"], record["revision"])
    bound = lib.bind(record["id"], {"project": str(project), "other": str(other)}, updated["revision"])
    first, second = project / "util.py", other / "util.py"
    second.write_text("print(1)")
    os.link(second, first)
    with pytest.raises(RemoteError, match="普通文件"):
        lib.export(bound["id"], ["util.py"])
    first.unlink()
    original = Path.lstat
    def denied(path):
        if path == first:
            raise PermissionError("fixture: inaccessible")
        return original(path)
    monkeypatch.setattr(Path, "lstat", denied)
    with pytest.raises(RemoteError, match="访问权限"):
        lib.export(bound["id"], ["util.py"])


def test_same_portable_parser_for_cli_save_and_import(document):
    raw = json.dumps(document).encode()
    assert parse_definition_json(raw) == document
    with pytest.raises(RemoteError, match="重名"):
        parse_definition_json(b'{"name":"original",' + raw[1:])


def test_shared_terminal_order_preserves_independent_and_exclusive_branches(document):
    def session(key, needs, source=None, when="success"):
        result = {"id": key, "label": key, "kind": "session", "role": "board", "needs": needs,
                  "when": when, "action": "show", "expect": "ok"}
        if source:
            result["session_from"] = source
        return result
    document["steps"] = [session("connect", []), session("a", ["connect"], "connect"),
                         session("b", ["connect"], "connect"), session("independent", [])]
    with pytest.raises(RemoteError, match="同时输入"):
        validate_definition(document)
    document["steps"][2]["when"] = "failure"
    assert validate_definition(document) == document
    document["steps"][2] = session("b", ["a"], "connect")
    assert validate_definition(document) == document
    document["steps"][2]["timeout"] = 61
    with pytest.raises(RemoteError, match="60 秒"):
        validate_definition(document)
    document["steps"][2].update(timeout=60, expect="x" * 2049)
    with pytest.raises(RemoteError, match="2048"):
        validate_definition(document)


@pytest.mark.parametrize("value", ["../parent", "file/../inside", "/root", "c:/local", "scripts/CON", "scripts/CON.txt",
                                   "scripts/boot:other", "scripts/a\\b", "scripts/.", "s/a.", "s//a"])
def test_requires_are_portable_relative_paths(document, value):
    document["requires"].append(value)
    with pytest.raises(RemoteError):
        validate_definition(document)


@pytest.mark.parametrize("name", ["CON", "CON.txt"])
def test_export_replaces_reserved_windows_file_names(document, tmp_path, name):
    lib = WorkflowLibrary(tmp_path)
    saved = lib.save({**document, "name": name})
    assert lib.export(saved["id"])["name"] == f"workflow-{name}.rmg-flow.json"


def test_invalid_runtime_fields_and_old_plain_recipe(document):
    doc = copy.deepcopy(document)
    doc["bindings"] = {"board": "foreign"}
    with pytest.raises(RemoteError):
        validate_definition(doc)
    doc = copy.deepcopy(document)
    doc["steps"][0]["needs"] = ["check"]
    with pytest.raises(RemoteError, match="循环"):
        validate_definition(doc)
    doc = copy.deepcopy(document)
    doc["steps"][1]["source"] = "{{steps.check.output}}"
    with pytest.raises(RemoteError, match="上游"):
        validate_definition(doc)
    old = document["steps"][1]
    for field in ("workspace", "source", "destination"):
        del old[field]
    old["action"] = "将 {{steps.build.output}} 上传至暂存目录"
    assert validate_definition(document) == document  # The runner requests explicit transfer fields before use.


def changed_zip(p, mutate):
    with ZipFile(io.BytesIO(base64.b64decode(p["content_b64"]))) as original:
        files = [(info.filename, original.read(info)) for info in original.infolist()]
    buf = io.BytesIO()
    with ZipFile(buf, "w") as archive:
        for name, data in mutate(files):
            archive.writestr(name, data)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def test_reject_modified_unlisted_and_missing_zip_members(sender):
    lib, record, _ = sender
    p = lib.export(record["id"], ["scripts/build.py"])
    mutations = [lambda files: files[:-1],
                 lambda files: [(name,data + b"x" if name.startswith("scripts/") else data) for name,data in files],
                 lambda files: [*files, ("unlisted.txt", b"extra")],
                 lambda files: [*files, ("scripts/unlisted.py", b"extra")],
                 lambda files: [*files, ("scripts/large.py", b"0"*(1+MAX_SCRIPT))]]
    for change in mutations:
        with pytest.raises(RemoteError):
            lib.preview_import(changed_zip(p, change))
    link = ZipInfo("scripts/scripts/build.py")
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with pytest.raises(RemoteError):
        lib.preview_import(changed_zip(p,lambda files: [*files[:-1], (link,b"link")]))


def test_unusable_or_oversized_files_are_not_exported(sender):
    lib, record, project = sender
    part = project / "scripts/build.py"
    for data in (b"a"*(MAX_SCRIPT+1), b"data\x00more", b"\xff\xfe"):
        part.write_bytes(data)
        with pytest.raises(RemoteError):
            lib.export(record["id"], ["scripts/build.py"])
    with pytest.raises(RemoteError):
        lib.export(record["id"], ["other.py"])
    with pytest.raises(RemoteError):
        lib.preview_import(base64.b64encode(b" "*(MAX_PACKAGE+1)).decode())
    with pytest.raises(RemoteError):
        lib.preview_import(base64.b64encode(b'{"name":1,"name":2}').decode())
    with pytest.raises(RemoteError):
        lib.preview_import("invalid base64?")


def test_linked_project_scripts_not_shared(sender, tmp_path):
    lib, record, project = sender
    part = project / "scripts/build.py"
    outside = tmp_path / "elsewhere.py"
    outside.write_text("# local fixture")
    part.unlink()
    try:
        os.link(outside, part)
    except OSError:
        pytest.skip("Filesystem cannot make a hard link")
    with pytest.raises(RemoteError):
        lib.export(record["id"], ["scripts/build.py"])
    part.unlink()
    try:
        part.symlink_to(outside)
    except OSError:
        return  # Windows may allow hard links but lack symlink privilege.
    with pytest.raises(RemoteError):
        read_project_script(project, "scripts/build.py")


def test_missing_workspace_binding_and_attachment_pruning(sender, document):
    lib, record, _ = sender
    p = lib.export(record["id"], ["scripts/build.py"])
    imported = lib.import_copy(p["content_b64"], p["sha256"], "again")
    assert lib.export(imported["id"], ["scripts/build.py"])["scripts"][0]["source"] == "attachment"
    with pytest.raises(RemoteError, match="项目目录"):
        lib.export(imported["id"], ["scripts/check.py"])
    document["name"] = imported["name"]
    document["requires"].remove("scripts/build.py")
    docstep = document["steps"][0]
    del docstep["script"]
    docstep["action"] = "build"
    updated = lib.save(document, imported["id"], imported["revision"])
    assert updated["attachments"] == []


def test_preview_preserves_source_verbatim(sender, document):
    lib, record, project = sender
    body = "#!/bin/sh\r\n# demo 中文\r\n"
    (project / "scripts/build.py").write_bytes(body.encode("utf-8"))
    packet = lib.export(record["id"], ["scripts/build.py"])
    preview = lib.preview_import(packet["content_b64"])
    assert preview["scripts"][0] == {"path": "scripts/build.py","size":len(body.encode("utf-8")),
                                     "sha256":hashlib.sha256(body.encode()).hexdigest(),"content":body}
    doc = {**document, "description": "作者手填文字，供审阅"}
    value = lib.preview_import(base64.b64encode(json.dumps(doc,ensure_ascii=False).encode("utf-8")).decode())
    assert value["definition"] == doc

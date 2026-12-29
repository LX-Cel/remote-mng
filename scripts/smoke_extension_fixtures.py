"""Build real declarative and process extensions in the isolated console test home."""
import json

from remote_mng.extensions.contract import document
from remote_mng.extensions.packages import build
from remote_mng.extensions.registry import Registry
from remote_mng.extensions.scaffold import init


def extension_fixtures(home, root):
    registry = Registry(home)

    def install(directory, permissions=()):
        payload = build(directory)
        registry.install(payload["path"], payload["sha256"], list(permissions))

    def manifest_for(directory, template="action"):
        init(directory, "declarative", template=template)
        return document((directory / "extension.yaml").read_bytes())

    def publish(directory, spec, permissions=()):
        (directory / "extension.yaml").write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        install(directory, permissions)

    directory = root / "sample-action"
    init(directory, "python")
    entry = directory / "main.py"
    source = entry.read_text(encoding="utf-8")
    assert "    ctx.progress(50)" in source
    entry.write_text(source.replace("    ctx.progress(50)",
                     "    ctx.progress(50)\n    import os, time\n"
                     "    if data['text'] == 'no-reply':\n        os._exit(17)\n    time.sleep(1.2)"), encoding="utf-8")
    install(directory)

    directory = root / "sample-palette"
    spec = manifest_for(directory)
    sample = spec["capabilities"][0]
    spec["capabilities"] = [
        {**sample, "title": "同名操作", "id": "show", "contributions": ["workspace.actions"]},
        {**sample, "title": "同名操作", "id": "inspect", "contributions": ["workspace.actions", "terminal.actions"]},
    ]
    publish(directory, spec)

    for name in ("first-route", "second-route"):
        directory = root / name
        init(directory, "python", template="transport")
        install(directory, ["transport.open"])

    directory = root / "sample-adapter"
    init(directory, "declarative", template="adapter")
    install(directory)

    directory = root / "sample-receipt"
    spec = manifest_for(directory)
    spec["capabilities"][0].update(title="Transfer info", contributions=["workflow.steps"],
                                   permissions=["file.metadata.read"])
    publish(directory, spec, ["file.metadata.read"])

    directory = root / "sample-choice"
    spec = manifest_for(directory)
    action = spec["capabilities"][0]
    action.update(title="Choose format", contributions=["workflow.steps"])
    action["input"]["required"] = ["mode"]
    action["input"]["properties"]["mode"] = {"type": "string", "title": "Mode", "enum": ["short", "long"]}
    publish(directory, spec)

    directory = root / "sample-flag"
    spec = manifest_for(directory)
    spec["capabilities"][0].update(
        title="Remember flag", contributions=["workflow.steps"], result={"message": "OK"},
        input={"type": "object", "required": ["flag"], "properties": {"flag": {"type": "boolean", "title": "Flag"}}})
    publish(directory, spec)

    # Populate the picker only when the browser reaches the dense catalog scenario.
    for group in range(3):
        directory = root / f"adapters-{group}"
        spec = manifest_for(directory, "adapter")
        example = spec["capabilities"][0]
        spec["capabilities"] = [
            {**example, "id": f"profile-{i}", "title": f"入口 {i}" if i < 94 else "备用入口"}
            for i in range(group * 32, group * 32 + 32)
        ]
        publish(directory, spec)
        registry.change(directory.name, "disable")

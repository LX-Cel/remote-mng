"""Check the distributable without loading code from the archive."""
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile


def verify(package, root):
    with ZipFile(package) as vsix:
        files = vsix.namelist()
        media = {"base.css", "sidebar.css", "sidebar.js", "detail.css", "detail.js", "device.svg", "form.js", "terminal.css", "terminal.js", "observer.js"}
        terminal = {"xterm.js", "xterm-fit.js", "terminal-text.js", "xterm.css", "xterm-LICENSE"}
        expected = {"extension.vsixmanifest", "[Content_Types].xml", "extension/package.json",
                    "extension/LICENSE.txt", "extension/readme.md"}
        expected.update("extension/dist/" + p.stem + ".js" for p in (root / "src").glob("*.ts"))
        expected.update("extension/media/" + name for name in media)
        expected.update("extension/dist/terminal/" + name for name in terminal)
        if set(files) != expected or len(files) != len(expected):
            raise ValueError(f"Check VSIX contents for missing, extra or duplicate files: {set(files) ^ expected}")
        manifest = json.loads(vsix.read("extension/package.json"))
        # The host registers commands, views and settings from the packaged manifest before activation.
        if manifest != json.loads((root / "package.json").read_text(encoding="utf-8")):
            raise ValueError("Stale extension metadata or contribution points")
        if vsix.read("extension/readme.md").splitlines() != (root / "README.md").read_bytes().splitlines():
            raise ValueError("Stale extension instructions")
        if manifest["extensionKind"] != ["workspace"] or manifest.get("dependencies"):
            raise ValueError("Unexpected execution location or production dependency")
        if "extension/" + manifest["main"].removeprefix("./") not in files:
            raise ValueError("Entry point missing")
        for name in terminal:
            payload = vsix.read("extension/dist/terminal/" + name)
            if payload != (root.parents[1] / "src/remote_mng/assets/dashboard" / name).read_bytes():
                raise ValueError("Packaged terminal resource does not match the reviewed source")
        for name in files:
            if name.startswith(("extension/media/", "extension/dist/")):
                source = root / name.removeprefix("extension/")
                if vsix.read(name) != source.read_bytes():
                    raise ValueError("Stale payload: " + name)
        print(json.dumps({"files": len(files), "bytes": package.stat().st_size,
                          "version": manifest["version"], "sha256": sha256(package.read_bytes()).hexdigest()}))


if __name__ == "__main__":
    extension = Path(__file__).resolve().parents[1]
    verify(extension.parents[1] / ".test-state/vscode/remote-mng-dev.vsix", extension)

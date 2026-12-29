"""Check the distributable without loading code from the archive."""
import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import tomllib
from xml.etree import ElementTree
from zipfile import ZipFile


def verify(package, root):
    data = package.read_bytes()
    with ZipFile(BytesIO(data)) as vsix:
        files = vsix.namelist()
        media = {"base.css", "sidebar.css", "sidebar.js", "detail.css", "detail.js", "device.svg", "form.js", "terminal.css", "terminal.js", "observer.js", "viewport.js"}
        terminal = {"xterm.js", "xterm-fit.js", "terminal-text.js", "xterm.css", "xterm-LICENSE"}
        expected = {"extension.vsixmanifest", "[Content_Types].xml", "extension/package.json",
                    "extension/LICENSE.txt", "extension/readme.md"}
        expected.add("extension/dist/rmg-build.json")
        expected.update("extension/dist/" + p.stem + ".js" for p in (root / "src").glob("*.ts"))
        expected.update("extension/media/" + name for name in media)
        expected.update("extension/dist/terminal/" + name for name in terminal)
        if set(files) != expected or len(files) != len(expected):
            raise ValueError(f"Check VSIX contents for missing, extra or duplicate files: {set(files) ^ expected}")
        manifest = json.loads(vsix.read("extension/package.json"))
        # The host registers commands, views and settings from the packaged manifest before activation.
        if manifest != json.loads((root / "package.json").read_text(encoding="utf-8")):
            raise ValueError("Stale extension metadata or contribution points")
        check_versions(root, manifest, vsix.read("extension.vsixmanifest"))
        check_revision(vsix.read("extension/dist/rmg-build.json"), root)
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
        print(json.dumps({"files": len(files), "bytes": len(data),
                          "version": manifest["version"], "sha256": sha256(data).hexdigest()}))
        return data


def check_revision(data, root):
    revision = subprocess.check_output(["git", "rev-parse", "--verify", "HEAD"], cwd=root, text=True).strip()
    meta = json.loads(data)
    if type(meta.get("apiVersion")) is not int or meta != {"apiVersion": 1, "revision": revision}:
        raise ValueError("VSIX and core must share the same revision and packaging API")


def check_versions(root, manifest, xml):
    version = tomllib.loads((root.parents[1] / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    lock = json.loads((root / "package-lock.json").read_text(encoding="utf-8"))
    if any(item.get("version") != version for item in (manifest, lock, lock["packages"][""])):
        raise ValueError("Extension, package lock and CLI version must match")
    identities = ElementTree.fromstring(xml).findall("./{*}Metadata/{*}Identity")
    expected = {"Id": manifest["name"], "Publisher": manifest["publisher"], "Version": version}
    if len(identities) != 1 or any(identities[0].get(k) != v for k, v in expected.items()):
        raise ValueError("VSIX identity differs from the package manifest")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Stage the validated VSIX and SHA-256 in this release directory")
    parser.add_argument("--verify", action="store_true", help="Verify the staged files without writing")
    args = parser.parse_args()
    if args.verify and not args.output:
        parser.error("--verify requires --output")
    extension = Path(__file__).resolve().parents[1]
    repo = extension.parents[1]
    data = verify(repo / ".test-state/vscode/remote-mng-dev.vsix", extension)
    if args.output:
        sys.path.insert(0, str(repo / "scripts"))
        from release_handoff import source_version
        from release_pair import asset_pair
        from remote_mng.release_assets import vscode_extension_name

        version = source_version()
        asset_pair(args.output, version, vscode_extension_name(version), data, verify=args.verify)


if __name__ == "__main__":
    main()

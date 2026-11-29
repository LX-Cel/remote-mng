"""Exercise the newest two published Windows releases using an isolated real update worker."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from remote_mng.distribution import _extract
from remote_mng.release_assets import standalone_archive_name


def gh(*args):
    return subprocess.check_output(["gh", *map(str, args)], text=True, encoding="utf-8")


def stage(directory, tag, *, unpack=False):
    name = standalone_archive_name(tag[1:], "windows-x86_64")
    directory.mkdir()
    gh("release", "download", tag, "--pattern", name, "--pattern", name + ".sha256", "--dir", directory)
    archive = directory / name
    checksum = (directory / (name + ".sha256")).read_text(encoding="ascii").split()
    assets = json.loads(gh("release", "view", tag, "--json", "assets"))["assets"]
    entry = next(item for item in assets if item["name"] == name)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if (checksum != [digest, name] or entry["digest"] != "sha256:" + digest
            or entry["size"] != archive.stat().st_size):
        raise ValueError(f"{tag} package differs from its published size or digest")
    if unpack:
        contents = directory / "onedir/rmg"
        contents.mkdir(parents=True)
        manifest = _extract(archive, digest, contents)
        if manifest["version"] != tag[1:]:
            raise ValueError("Archive version differs from release tag")
    result = directory / "build-result.json"
    result.write_text(json.dumps({"version": tag[1:], "platform": "windows-x86_64",
                                 "artifact": str(archive), "bytes": archive.stat().st_size,
                                 "sha256": digest}), encoding="utf-8")
    return result


def main():
    if os.name != "nt":
        raise SystemExit("Use the dedicated Windows acceptance environment")
    releases = json.loads(gh("release", "list", "--exclude-drafts", "--limit", "100", "--json", "tagName"))
    tags = sorted((tuple(map(int, r["tagName"][1:].split("."))), r["tagName"]) for r in releases
                  if re.fullmatch(r"v\d+\.\d+\.\d+", r["tagName"]))
    if len(tags) < 2:
        raise ValueError("Two published releases are required")
    output = Path("dist/regular-windows-worker.json")
    output.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="rmg-windows-packages-") as temp:
        base = Path(temp)
        previous = stage(base / "previous", tags[-2][1])
        current = stage(base / "current", tags[-1][1], unpack=True)
        proc = subprocess.run([sys.executable, str(Path(__file__).with_name("smoke_update.py")),
                               "--build-result", str(current), "--previous-build-result", str(previous)])
        report = current.with_name("worker-smoke-result.json")
        if report.is_file():
            output.write_bytes(report.read_bytes())
        return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())

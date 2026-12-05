"""Seal validated release assets for cross-runner handoff; never unpack or run their payloads."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import tomllib
import zipfile

from publish_verified_release import packages

ROOT = Path(__file__).resolve().parents[1]
MAX_TOTAL = 4 * 1024**3
MAX_FILE = 2 * 1024**3
MAX_SIDECAR = 512
BLOCK = 1024**2


def source_version():
    with (ROOT / "pyproject.toml").open("rb") as source:
        version = tomllib.load(source)["project"]["version"]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Invalid project version")
    return version


def checksum(digest, name):
    return f"{digest}  {name}\n".encode("ascii")


def check_size(size, limit):
    if not 0 < size <= limit:
        raise ValueError("Release handoff exceeds size bounds or contains an empty file")


def copy_digest(source, dest, size):
    digest = hashlib.sha256()
    copied = 0
    while chunk := source.read(BLOCK):
        copied += len(chunk)
        if copied > size:
            raise ValueError("Payload grew during handoff")
        dest.write(chunk)
        digest.update(chunk)
    if copied != size:
        raise ValueError("Incomplete payload")
    return digest.hexdigest()


def regular_size(path, limit):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"Expected a regular release file: {path.name}")
    check_size(info.st_size, limit)
    return info.st_size


def pack(platform):
    directory = Path("dist/release")
    build = json.loads((directory / "build-result.json").read_text(encoding="utf-8"))
    version = source_version()
    if build.get("version") != version or build.get("platform") != platform + "-x86_64":
        raise ValueError("Build identity differs from the selected platform or project version")
    destination = Path("dist/handoff") / platform
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination) as staging:
        temporary = Path(staging) / "packages.zip"
        total = 0
        with zipfile.ZipFile(temporary, "x", compression=zipfile.ZIP_STORED) as archive:
            for name in packages(version, platform):
                path = directory / name
                size = regular_size(path, MAX_FILE)
                info = zipfile.ZipInfo(name)
                info.file_size = size
                total += size
                check_size(total, MAX_TOTAL)
                with path.open("rb") as source, archive.open(info, "w") as member:
                    digest = copy_digest(source, member, size)
                line = checksum(digest, name)
                sidecar = path.with_name(name + ".sha256")
                if sidecar.exists() or sidecar.is_symlink():
                    regular_size(sidecar, MAX_SIDECAR)
                    if sidecar.read_text(encoding="utf-8-sig").splitlines() != [line.decode("ascii").rstrip("\n")]:
                        raise ValueError(f"Build sidecar disagrees with {name}")
                archive.writestr(zipfile.ZipInfo(name + ".sha256"), line)
                total += len(line)
                check_size(total, MAX_TOTAL)
        with temporary.open("rb") as sealed:
            digest = hashlib.file_digest(sealed, "sha256").hexdigest()
        temporary.replace(destination / "packages.zip")
    return digest


def members(archive, names):
    entries = archive.infolist()
    expected = set(names) | {name + ".sha256" for name in names}
    if len(entries) != len(expected) or {entry.orig_filename for entry in entries} != expected:
        raise ValueError("Unexpected, duplicate or missing handoff members")
    check_size(sum(entry.file_size for entry in entries), MAX_TOTAL)
    for entry in entries:
        check_size(entry.file_size, MAX_SIDECAR if entry.filename.endswith(".sha256") else MAX_FILE)
        mode = stat.S_IFMT(entry.external_attr >> 16)
        if (entry.compress_type != zipfile.ZIP_STORED or entry.flag_bits & 1 or entry.file_size != entry.compress_size
                or mode not in {0, stat.S_IFREG} or entry.is_dir()):
            raise ValueError(f"Expected an uncompressed regular member: {entry.filename}")


def verify(platform, expected_digest, *, sealed=None, destination=None):
    if not isinstance(expected_digest, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", expected_digest):
        raise ValueError("EXPECTED_DIGEST must be a SHA-256 from the corresponding build job")
    destination = destination if destination is not None else Path("dist") / platform
    sealed = sealed if sealed is not None else Path("dist/handoff") / platform / "packages.zip"
    regular_size(sealed, MAX_TOTAL + 65536)
    names = packages(source_version(), platform)
    with sealed.open("rb") as source:
        actual = hashlib.file_digest(source, "sha256").hexdigest()
        if actual != expected_digest.lower():
            raise ValueError("Handoff checksum disagrees with the build job")
        source.seek(0)
        with zipfile.ZipFile(source) as archive, tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
            members(archive, names)
            ready = Path(temporary) / "verified"
            ready.mkdir()
            for name in names:
                with archive.open(name) as member, (ready / name).open("xb") as output:
                    digest = copy_digest(member, output, archive.getinfo(name).file_size)
                sidecar = name + ".sha256"
                canonical = checksum(digest, name)
                if archive.read(sidecar) != canonical:
                    raise ValueError(f"Handoff sidecar disagrees with {name}")
                (ready / sidecar).write_bytes(canonical)
            if destination.exists() or destination.is_symlink():
                raise ValueError(f"Output directory already exists: {destination}")
            ready.rename(destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["pack", "verify"])
    parser.add_argument("--platform", required=True, choices=["windows", "linux"])
    args = parser.parse_args()
    if args.action == "pack":
        digest = pack(args.platform)
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8", newline="\n") as output:
            output.write(f"{args.platform}_digest={digest}\n")
    else:
        verify(args.platform, os.environ.get("EXPECTED_DIGEST"))


if __name__ == "__main__":
    main()

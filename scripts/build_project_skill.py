"""Build or verify the portable Claude Code project Skill from this checkout."""
import argparse
import hashlib
from io import BytesIO
import json
from pathlib import Path
import stat
import zipfile

from release_handoff import ROOT, checksum, source_version
from remote_mng import skill_install
from remote_mng.release_assets import project_skill_archive_name


def archive_bytes(version):
    if Path(skill_install.__file__).resolve() != ROOT / "src/remote_mng/skill_install.py":
        raise ValueError("Use the locked editable installation from this checkout")
    files, manifest = skill_install._project_files()
    prefix = f"claude_skill/{skill_install.SKILL_NAME}/"
    members = {path.removeprefix(prefix) for path in skill_install.RUNTIME_RESOURCES if path.startswith(prefix)}
    members.add(".gitattributes")
    manifest_name = skill_install.MANIFEST_NAME
    if set(files) != members | {manifest_name} or len({name.casefold() for name in files}) != len(files):
        raise ValueError("Unexpected, missing or conflicting project Skill files")
    expected = {
        "format": 1, "managed_by": skill_install._PROJECT_OWNER, "package_version": version,
        "files": {name: hashlib.sha256(files[name]).hexdigest() for name in members},
    }
    if manifest != expected or files[manifest_name] != skill_install._manifest_bytes(expected):
        raise ValueError("Project Skill manifest differs from the source version or the packaged files")

    # Fixed ZIP timestamps, Unix modes, ordering and no zlib dependency.
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED, allowZip64=False) as archive:
        for name, data in sorted(files.items()):
            if name != manifest_name:
                skill_install._relative(name)
            if b"{{RMG_" in data:
                raise ValueError("Unresolved project Skill template")
            entry = zipfile.ZipInfo(f"{skill_install.SKILL_NAME}/{name}")
            entry.create_system = 3
            executable = name.startswith("scripts/") and name.endswith(".sh")
            entry.external_attr = (stat.S_IFREG | (0o755 if executable else 0o644)) << 16
            archive.writestr(entry, data)
    return buffer.getvalue()


def build(output: Path, *, verify=False):
    version = source_version()
    name = project_skill_archive_name(version)
    data = archive_bytes(version)
    digest = hashlib.sha256(data).hexdigest()
    output = output.absolute()
    skill_install._safe_chain(output, directory=True)
    pending = {}
    for filename, payload in ((name, data), (name + ".sha256", checksum(digest, name))):
        path = output / filename
        skill_install._safe_chain(path)
        try:
            info = path.lstat()
        except FileNotFoundError:
            if verify:
                raise ValueError(f"Missing project Skill asset: {filename}") from None
            pending[path] = payload
            continue
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_size != len(payload) or path.read_bytes() != payload):
            raise ValueError(f"Unexpected project Skill asset: {filename}")
    if pending:
        output.mkdir(parents=True, exist_ok=True)
        for path, payload in pending.items():
            with path.open("xb") as handle:
                handle.write(payload)
    return {"version": version, "asset": name, "bytes": len(data), "sha256": digest}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="Directory for the ZIP and its SHA-256 file")
    parser.add_argument("--verify", action="store_true", help="Check both files against source without writing")
    args = parser.parse_args()
    print(json.dumps(build(args.output, verify=args.verify)))


if __name__ == "__main__":
    main()

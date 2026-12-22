"""The standalone Skill archivist must work without an installed CLI or PATH tools."""

import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import zipfile

import pytest

from test_skill_install import bash_executable

SCRIPT = Path(__file__).parents[1] / "src/remote_mng/assets/claude_skill/remote-mng/scripts/skill-files.sh"
MANIFEST = ".remote-mng-install.json"
VERSION = "0.33.0"
SCRIPTS = ("rmg", "prepare", "skill-update", "skill-files", "skill-release")


def package(*, version=VERSION, owner="remote-mng.project-skill", missing=None, extra=None):
    files = {"SKILL.md": b"private-content\r\n", ".gitattributes": b"* text eol=lf\n",
             "references/中文.md": b"\x00\xff\n", "references/.hidden": b""}
    for name in SCRIPTS:
        files[f"scripts/{name}.sh"] = b"#!/bin/sh\nexit 99\n"
    if missing:
        del files[missing]
    files.update(extra or {})
    manifest = {"files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
                "format": 1, "managed_by": owner, "package_version": version}
    files[MANIFEST] = (json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
    return files


def checkout(folder, files):
    for name, payload in files.items():
        path = folder / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(payload)
    return folder


def archive(path, files, *, prefix="remote-mng/", mode=stat.S_IFREG):
    with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            entry = zipfile.ZipInfo(prefix + name)
            entry.create_system = 3
            entry.external_attr = ((mode if name == "SKILL.md" else stat.S_IFREG) | 0o755) << 16
            z.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED)
    return path


@pytest.fixture
def invoke(tmp_path):
    bash = bash_executable()
    home = tmp_path / "local"
    home.mkdir()
    system = {k: os.environ[k] for k in ("WINDIR", "SYSTEMROOT", "LANG") if k in os.environ}
    env = dict(system, HOME=str(home), USERPROFILE=str(home), APPDATA=str(home), LOCALAPPDATA=str(home),
               PATH=str(home), TEMP=str(home), TMP=str(home), MSYS2_ARG_CONV_EXCL="*")

    def shell_path(path):
        if os.name == "nt" and path.drive:
            return f"/{path.drive[0].lower()}{path.as_posix()[2:]}"
        return path.as_posix()

    def call(mode, *paths, ok=False):
        result = subprocess.run([bash, "--noprofile", "--norc", shell_path(SCRIPT), mode, *map(shell_path, paths)],
                                cwd=home, env=env, input="", capture_output=True, encoding="utf-8", timeout=25)
        if ok:
            assert result.returncode == 0 and result.stdout == VERSION + "\n", result.stderr
            assert not result.stderr
        else:
            assert result.returncode != 0 and not result.stdout
            assert "remote-mng:" in result.stderr and "private-content" not in result.stderr

    yield call
    assert not list(tmp_path.rglob(".rmg-files-*"))


def test_local_zip_round_trip_preserves_every_byte(tmp_path, invoke):
    folder = tmp_path / "member's 项目" / ".remote-mng-skill-A1234567"
    folder.mkdir(parents=True)
    files = package()
    bundle = archive(folder / "发行包.zip", files)
    src, dst, backup = folder / "current", folder / "restored", folder / "backup.zip"
    invoke("unpack", bundle, src, ok=True)
    invoke("verify", src, ok=True)
    invoke("pack", src, backup, ok=True)
    with zipfile.ZipFile(backup) as z:
        assert {name: z.read(name) for name in z.namelist()} == {f"remote-mng/{k}": v for k, v in files.items()}
    invoke("unpack", backup, dst, ok=True)
    for root in (src, dst):
        assert {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()} == files
        if os.name == "posix":
            assert os.access(root / "scripts/rmg.sh", os.X_OK)


@pytest.mark.parametrize("problem", ["extra", "empty", "edited", "missing", "linked", "hardlink", "manifest"])
def test_local_tree_refuses_changes(tmp_path, invoke, problem):
    files = package()
    root = checkout(tmp_path / "working", files)
    if problem == "extra":
        (root / ".private").write_text("private-content")
    elif problem == "empty":
        (root / "references/empty").mkdir()
    elif problem == "edited":
        (root / "SKILL.md").write_bytes(b"changed")
    elif problem == "missing":
        (root / "references/.hidden").unlink()
    elif problem == "hardlink":
        os.link(root / "SKILL.md", tmp_path / "copy")
    elif problem == "manifest":
        (root / MANIFEST).write_bytes(files[MANIFEST] + b"\n")
    else:
        real = tmp_path / "other"
        alias = root / "scripts"
        alias.rename(real)
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(real), str(alias))
        else:
            alias.symlink_to(real, target_is_directory=True)
    try:
        invoke("verify", root)
        if problem in ("edited", "linked", "hardlink"):
            target = tmp_path / "no.zip"
            invoke("pack", root, target)
            assert not target.exists()
    finally:
        if problem == "linked":
            if os.name == "nt":
                alias.rmdir()
            else:
                alias.unlink()
            assert (real / "rmg.sh").read_bytes() == files["scripts/rmg.sh"]


@pytest.mark.parametrize("change", [
    {"version": "0.033.0"}, {"version": "0.33.0-rc.1"}, {"version": "0.33.1000000000"},
    {"owner": "remote-mng.skill-install"}, {"missing": ".gitattributes"}, {"missing": "scripts/skill-update.sh"},
    {"missing": "scripts/skill-files.sh"}, {"missing": "scripts/skill-release.sh"},
    {"extra": {"../../escape": b""}}, {"extra": {"references\\..\\escape": b""}},
    {"extra": {"scripts/CON.txt": b""}}, {"extra": {"bad:ads": b""}}, {"extra": {"scripts/": b""}},
    {"extra": {"SCRIPTS/code.sh": b""}}, {"extra": {"skill.md": b""}},
])
def test_reject_unsafe_or_unsupported_manifest_even_if_digests_match(tmp_path, invoke, change):
    bundle = archive(tmp_path / "in.zip", package(**change))
    destination = tmp_path / "new"
    invoke("unpack", bundle, destination)
    assert not destination.exists() and not (tmp_path / "escape").exists()


@pytest.mark.parametrize("problem", ["wrong-root", "duplicate", "link", "modified", "large", "invalid", "hardlink"])
def test_archive_members_and_limits(tmp_path, invoke, problem):
    files = package()
    if problem == "large":
        files = package(extra={"large": bytes(8 * 1024**2)})
    if problem == "modified":
        files["SKILL.md"] = b"modified"
    bundle = archive(tmp_path / "in.zip", files, prefix="other/" if problem == "wrong-root" else "remote-mng/",
                     mode=stat.S_IFLNK if problem == "link" else stat.S_IFREG)
    if problem == "duplicate":
        with zipfile.ZipFile(bundle, "a") as z, pytest.warns(UserWarning, match="Duplicate"):
            z.writestr("remote-mng/SKILL.md", files["SKILL.md"])
    elif problem == "invalid":
        bundle.write_bytes(b"not a zip")
    elif problem == "hardlink":
        os.link(bundle, tmp_path / "linked.zip")
    target = tmp_path / "unpacked"
    invoke("unpack", bundle, target)
    assert not target.exists()


def test_long_cache_path_for_preview_and_backup(tmp_path, invoke):
    folder = tmp_path
    while len(str(folder)) < 270:
        folder /= "deep-cache"
    folder.mkdir(parents=True)
    source = archive(folder / "candidate.zip", package())
    invoke("unpack", source, folder / "preview", ok=True)
    invoke("verify", folder / "preview", ok=True)
    invoke("pack", folder / "preview", folder / "backup.zip", ok=True)


def test_reject_existing_targets_and_nested_backups(tmp_path, invoke):
    files = package()
    root = checkout(tmp_path / "original", files)
    bundle = archive(tmp_path / "release.zip", files)
    dest = tmp_path / "user-data"
    dest.mkdir()
    (dest / "notes.txt").write_bytes(b"untouched")
    old = bundle.read_bytes()
    invoke("unpack", bundle, dest)
    invoke("pack", root, bundle)
    invoke("pack", root, root / "new.zip")
    invoke("verify", Path("relative"))
    assert bundle.read_bytes() == old
    assert not (root / "new.zip").exists()
    assert list(dest.iterdir()) == [dest / "notes.txt"]
    assert (dest / "notes.txt").read_bytes() == b"untouched"

"""The project Skill ZIP is a reproducible copy of the project installation."""
import hashlib
import json
from pathlib import Path
import stat
import subprocess
import sys
import zipfile

import pytest

from remote_mng import __version__, skill_install

ROOT = Path(__file__).resolve().parents[1]
ASSET = f"remote-mng-{__version__}-skill.zip"


@pytest.fixture
def builder(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    for variable in ("RMG_CLI", "RMG_HOME", "CLAUDE_CONFIG_DIR", "RMG_INSTALL_ROOT"):
        monkeypatch.setenv(variable, str(tmp_path / "private sentinel" / variable))
    import build_project_skill
    return build_project_skill


def test_zip_entry_point_is_portable_and_recognized_after_extraction(builder, tmp_path, monkeypatch):
    output = tmp_path / "first build"
    command = [sys.executable, str(ROOT / "scripts/build_project_skill.py"), "--output", str(output)]

    def run(*args):
        result = subprocess.run([*command, *args], cwd=tmp_path, check=True, timeout=15, capture_output=True)
        return json.loads(result.stdout)

    info = run()
    assert set(path.name for path in output.iterdir()) == {ASSET, ASSET + ".sha256"}
    payload = (output / ASSET).read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    assert info == {"version": __version__, "asset": ASSET, "bytes": len(payload), "sha256": digest}
    assert (output / (ASSET + ".sha256")).read_bytes() == f"{digest}  {ASSET}\n".encode()
    assert run("--verify") == run() == info
    monkeypatch.setenv("RMG_CLI", str(tmp_path / "different CLI"))
    other = tmp_path / "other"
    assert builder.build(other) == info and (other / ASSET).read_bytes() == payload
    assert not (tmp_path / "private sentinel").exists()

    expected, _ = skill_install._project_files()
    required = {"SKILL.md", "scripts/rmg.sh", "scripts/prepare.sh", ".gitattributes", skill_install.MANIFEST_NAME,
                "scripts/skill-update.sh", "scripts/skill-files.sh", "scripts/skill-release.sh", "references/skill-updates.md"}
    assert required <= expected.keys()
    project = tmp_path / "project"
    with zipfile.ZipFile(output / ASSET) as archive:
        assert archive.namelist() == [f"remote-mng/{name}" for name in sorted(expected)]
        for item in archive.infolist():
            name = item.filename.removeprefix("remote-mng/")
            assert item.date_time == (1980, 1, 1, 0, 0, 0)
            assert item.create_system == 3 and stat.S_ISREG(item.external_attr >> 16)
            assert stat.S_IMODE(item.external_attr >> 16) == (0o755 if name.endswith(".sh") else 0o644)
            assert archive.read(item) == expected[name]
        archive.extractall(project / ".claude/skills")
    content = b"\n".join(expected.values())
    for private in ("private sentinel", str(tmp_path), tmp_path.as_posix(), sys.executable, str(ROOT), ROOT.as_posix()):
        assert private.encode() not in content
    result = skill_install.project_skill("status", project)
    assert result["integrity"] == "verified" and result["package_version"] == __version__


def test_linux_handoff_requires_and_preserves_the_portable_archive(builder, tmp_path, monkeypatch):
    import release_handoff

    monkeypatch.chdir(tmp_path)
    output = Path("dist/release")
    output.mkdir(parents=True)
    (output / "build-result.json").write_text(
        json.dumps({"version": __version__, "platform": "linux-x86_64"}), encoding="utf-8"
    )
    for name in release_handoff.packages(__version__, "linux"):
        if name != ASSET:
            (output / name).write_bytes(b"fixture")
    with pytest.raises(FileNotFoundError):
        release_handoff.pack("linux")
    expected = builder.build(output)
    seal = release_handoff.pack("linux")
    release_handoff.verify("linux", seal)
    assert builder.build(Path("dist/linux"), verify=True) == expected


def test_verify_is_read_only_and_rebuild_never_overwrites_different_files(builder, tmp_path):
    output = tmp_path / "release"
    with pytest.raises(ValueError, match="Missing"):
        builder.build(output, verify=True)
    assert not output.exists()
    output.mkdir()
    sidecar = output / (ASSET + ".sha256")
    sidecar.write_bytes(b"other checksum")
    with pytest.raises(ValueError, match="Unexpected"):
        builder.build(output)
    assert not (output / ASSET).exists() and sidecar.read_bytes() == b"other checksum"

    changed = b"another archive"
    (output / ASSET).write_bytes(changed)
    sidecar.write_bytes(f"{hashlib.sha256(changed).hexdigest()}  {ASSET}\n".encode("ascii"))
    for verify in (True, False):
        with pytest.raises(ValueError, match="Unexpected"):
            builder.build(output, verify=verify)
        assert (output / ASSET).read_bytes() == changed


@pytest.mark.parametrize("change", ["extra", "version", "template", "traversal"])
def test_rejects_nonportable_members_before_writing(builder, tmp_path, monkeypatch, change):
    files, manifest = skill_install._project_files()
    if change == "version":
        monkeypatch.setattr(builder, "source_version", lambda: "999.999.999")
    elif change == "extra":
        files["personal.md"] = b"private"
    else:
        files.pop(skill_install.MANIFEST_NAME)
        if change == "traversal":
            monkeypatch.setattr(skill_install, "RUNTIME_RESOURCES",
                                (*skill_install.RUNTIME_RESOURCES, "claude_skill/remote-mng/../private"))
            files["../private"] = b"outside"
        else:
            files["SKILL.md"] += b"{{RMG_COMMAND_JSON}}"
        files, manifest = skill_install._build_manifest(files, {"format": 1, "managed_by": manifest["managed_by"]})
    monkeypatch.setattr(skill_install, "_project_files", lambda: (files, manifest))
    with pytest.raises(ValueError):
        builder.build(tmp_path / "output")
    assert not (tmp_path / "output").exists()

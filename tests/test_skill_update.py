"""Exercise a real standalone Skill with an empty PATH, no rmg, and no network."""

import hashlib
import os
from pathlib import Path
import subprocess
import zipfile

import pytest

from remote_mng import skill_install
from test_skill_install import bash_executable

ENTRY = ".claude/skills/remote-mng/scripts/skill-update.sh"
MANIFEST = skill_install.MANIFEST_NAME


def tree(directory):
    return {p.relative_to(directory).as_posix(): p.read_bytes() for p in directory.rglob("*") if p.is_file()}


@pytest.fixture
def standalone(tmp_path, monkeypatch):
    bash = bash_executable()
    home = tmp_path / "local"
    home.mkdir()
    project = tmp_path / "member's 项目"
    skill = project / ".claude/skills/remote-mng"
    profile = home / "personal"
    personal = profile / "skills/remote-mng"
    personal.mkdir(parents=True)
    (personal / "USER.md").write_text("preserve")
    system = {k: os.environ[k] for k in ("WINDIR", "SYSTEMROOT", "LANG") if k in os.environ}
    env = dict(system, HOME=str(home), USERPROFILE=str(home), APPDATA=str(home), LOCALAPPDATA=str(home),
               PATH=str(home), TEMP=str(home), TMP=str(home), MSYS2_ARG_CONV_EXCL="*",
               RMG_HOME=str(home / "untouched"), CLAUDE_CONFIG_DIR=str(profile),
               RMG_SKILL_HOME=str(home / "cache"), RMG_SKILL_DOWNLOAD="disabled")

    def build(version, **edits):
        monkeypatch.setattr(skill_install, "__version__", version)
        files = skill_install._source_files()
        for name, prefix in edits.items():
            files[name] = prefix + files[name]
        with monkeypatch.context() as patch:
            patch.setattr(skill_install, "_source_files", lambda: files)
            return skill_install._project_files()[0]

    def install(**edits):
        for name, data in build("0.33.0", **edits).items():
            path = skill / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    def archive(version="0.34.0", **edits):
        path = home / f"{version} 离线包.zip"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data in build(version, **edits).items():
                z.writestr("remote-mng/" + name, data)
        return str(path), hashlib.sha256(path.read_bytes()).hexdigest()

    def call(*args, error=False, **overrides):
        p = subprocess.run([bash, "--noprofile", "--norc", ENTRY, *args], env={**env, **overrides},
                           cwd=project, input="", capture_output=True, encoding="utf-8", timeout=90)
        assert (p.returncode != 0) == error, (p.stdout, p.stderr)
        return dict(line.split("=", 1) for line in p.stdout.splitlines() if "=" in line)

    install()
    yield skill, install, archive, call
    assert tree(personal) == {"USER.md": b"preserve"}
    assert not (home / "untouched").exists()
    assert not list(skill.parent.glob(".remote-mng-swap.*"))
    assert not (skill.parent / ".remote-mng-project.lock").exists()


def test_standalone_round_trip(standalone):
    skill, _, archive, call = standalone
    before = tree(skill)
    path, sha = archive()
    preview = call("check", "--offline", path, sha.upper())
    assert (preview["current"], preview["candidate"], preview["action"]) == ("0.33.0", "0.34.0", "update")
    assert preview["plan"] == sha and preview["state"] == "review"
    assert preview["warning"] == "personal_skill_also_present" and tree(skill) == before
    Path(path).rename(Path(path).with_suffix(".moved"))
    result = call("update", preview["manifest"], sha)
    assert result["installed"] == "0.34.0" and result["state"] == "completed"
    call("update", preview["manifest"], sha, error=True)
    history = call("history")
    assert history["manifest"] == result["installed_manifest"]
    assert history["backup"] == "0.33.0 " + result["backup"]
    rollback = call("check", "--backup", result["backup"])
    assert rollback["action"] == "rollback" and rollback["source"] == "backup"
    restored = call("rollback", history["manifest"], result["backup"])
    assert restored["installed_manifest"] == preview["manifest"]
    assert tree(skill) == before and call("status")["state"] == "verified"
    assert len(list(Path(path).parent.glob("cache/skill-updates/*/backups/*.zip"))) == 2
    resume = call("check", "--backup", restored["backup"])
    assert resume["action"] == "update" and resume["candidate"] == "0.34.0"
    saved, = Path(path).parent.glob("cache/skill-updates/*/backups/0.34.0-*.zip")
    saved.write_bytes(b"broken")
    assert call("history")["warning"] == "unverified_backup"
    call("check", "--backup", restored["backup"], error=True)


def test_preview_and_apply_refuse_conflicts(standalone):
    skill, _, archive, call = standalone
    before = tree(skill)
    path, sha = archive()
    call("check", "--offline", path, "a" * 64, error=True)
    call("check", "--offline", path, sha, error=True, RMG_SKILL_HOME=str(skill.parents[2] / "cache"))
    call("check", "--offline", path, sha, error=True, RMG_SKILL_HOME=str(skill.parents[2] / "cache"),
         CLAUDE_CONFIG_DIR=str(skill.parents[1]))
    assert not (skill.parents[2] / "cache").exists()
    preview = call("check", "--offline", path, sha)
    manifest = preview["manifest"]
    call("update", "0" * 64, sha, error=True)
    call("rollback", manifest, sha, error=True)
    lock = skill.parent / ".remote-mng-project.lock"
    lock.write_text("someone else")
    call("update", manifest, sha, error=True)
    assert lock.read_text() == "someone else"
    lock.rename(Path(path).parent / "old-lock")
    plan, = Path(path).parent.glob("cache/skill-updates/*/plans/*.zip")
    plan.write_bytes(b"broken")
    call("update", manifest, sha, error=True)
    assert tree(skill) == before
    (skill / "USER.md").write_text("mine")
    call("check", "--offline", path, sha, error=True)
    assert tree(skill) == {**before, "USER.md": b"mine"}


def test_status_does_not_execute_a_changed_verifier(standalone):
    skill, _, _, call = standalone
    (skill / "scripts/skill-files.sh").write_bytes(b'printf changed > "$HOME/ran-verifier"\n')
    call("status", error=True)
    assert not (skill.parents[3] / "local/ran-verifier").exists()


def test_explicit_older_release_and_same_version(standalone):
    skill, _, archive, call = standalone
    before = tree(skill)
    assert call("check", "--offline", *archive("0.33.0"))["state"] == "unchanged"
    call("check", "--offline", *archive("0.33.0", **{"SKILL.md": b"unexpected"}), error=True)
    older = call("check", "--offline", *archive("0.32.0"))
    assert older["action"] == "rollback"
    call("update", older["manifest"], older["plan"], error=True)
    assert tree(skill) == before
    result = call("rollback", older["manifest"], older["plan"])
    assert result["installed"] == "0.32.0" and call("status")["current"] == "0.32.0"


def test_failed_post_swap_check_restores_original(standalone):
    skill, install, archive, call = standalone
    fault = b"""if [[ $1 == verify && $2 == */skills/remote-mng ]] &&
      [[ $(<"$2/.remote-mng-install.json") == *'"package_version": "0.34.0"'* ]]; then
    printf concurrent > "$2/notes.txt"
    exit 2
fi
"""
    install(**{"scripts/skill-files.sh": fault})
    before = tree(skill)
    preview = call("check", "--offline", *archive())
    call("update", preview["manifest"], preview["plan"], error=True)
    assert tree(skill) == before and call("history")["backup"].startswith("0.33.0 ")
    preserved, = skill.parent.glob(".remote-mng-swap.*")
    assert (preserved / "unverified/notes.txt").read_bytes() == b"concurrent"
    preserved.rename(skill.parents[2] / "recovered")


def test_pinned_online_preview_and_local_apply(standalone):
    skill, install, archive, call = standalone
    mock = b"""case "$1 $2" in
    'check latest'|'check 0.34.0') printf '0.34.0\\t%s\\t%s\\n' "$SHA" "$SIZE";;
    'fetch 0.34.0') [[ $3 == "$SHA" ]] || exit 1; /usr/bin/cp "$HOME/mock.zip" "$4";;
    *) exit 1;;
esac
exit 0
"""
    install(**{"scripts/skill-release.sh": mock})
    path, sha = archive()
    bundle = Path(path).rename(Path(path).parent / "mock.zip")
    fake = {"SHA": sha, "SIZE": str(bundle.stat().st_size)}
    preview = call("check", **fake)
    assert preview["source"] == "github" and preview["plan"] == sha
    assert call("check", "--version", "0.34.0", **fake)["plan"] == sha
    call("check", "--version", "0.34.0", error=True, SHA=sha, SIZE="12")
    assert call("update", preview["manifest"], sha)["installed"] == "0.34.0"
    assert tree(skill)["scripts/skill-release.sh"] != mock

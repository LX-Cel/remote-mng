"""A partial, mismatched, or published release must never be overwritten."""
import json
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.fixture
def publisher(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import publish_verified_release
    return publish_verified_release


@pytest.mark.parametrize(("platform", "installer_suffix", "wheel"), [
    ("windows", "exe", []),
    ("linux", "run", ["remote_mng-1.2.3-py3-none-any.whl"]),
])
def test_publisher_keeps_existing_platform_asset_names(publisher, platform, installer_suffix, wheel):
    prefix = f"remote-mng-1.2.3-{platform}-x86_64"
    assert publisher.packages("1.2.3", platform) == [
        prefix + ".zip", prefix + f"-setup.{installer_suffix}", prefix + ".release.json", *wheel,
    ]


@pytest.mark.parametrize("entry", ["publish_verified_release.py", "release_handoff.py"])
def test_release_handoff_and_publication_need_only_checkout_and_standard_python(entry, tmp_path):
    script = Path(__file__).resolve().parents[1] / "scripts" / entry
    result = subprocess.run([sys.executable, "-E", "-S", str(script), "--help"], cwd=tmp_path,
                            capture_output=True, text=True, timeout=10, check=True)
    assert "usage:" in result.stdout


def test_stage_resumes_only_matching_files(publisher, monkeypatch, tmp_path):
    release = {"tagName": "v1.2.3", "isDraft": True, "targetCommitish": "commit", "assets": []}
    uploads = []

    def gh(*args):
        if args[0] == "api":
            return "commit"
        if args[:2] == ("release", "view"):
            return json.dumps(release)
        assert args[:3] == ("release", "upload", "v1.2.3")
        for path in args[3:]:
            uploads.append(path.name)
            release["assets"].append({"name": path.name, "size": path.stat().st_size,
                                      "state": "uploaded", "digest": "sha256:" + publisher.digest(path)})

    monkeypatch.setattr(publisher, "gh", gh)
    asset = tmp_path / "bundle.zip"
    asset.write_bytes(b"verified package")
    for _ in range(2):
        publisher.stage("v1.2.3", "commit", tmp_path, [asset.name])
    assert uploads == ["bundle.zip", "bundle.zip.sha256"]
    release["assets"][0]["size"] += 1
    with pytest.raises(RuntimeError, match="different bytes"):
        publisher.stage("v1.2.3", "commit", tmp_path, [asset.name])
    for key, value in (("targetCommitish", "f" * 40), ("isDraft", False)):
        with monkeypatch.context() as context:
            context.setitem(release, key, value)
            with pytest.raises(RuntimeError, match="unpublished draft"):
                publisher.stage("v1.2.3", "commit", tmp_path, [asset.name])


def test_publish_requires_both_platforms(publisher, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "scripts").mkdir()
    for name in ("install.sh", "install.ps1", "scripts/install-release.sh", "scripts/install-release.ps1"):
        (tmp_path / name).write_text("fixture")
    monkeypatch.setenv("RELEASE_TAG", "v1.2.3")
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    monkeypatch.setattr(sys, "argv", ["publisher", "publish"])
    monkeypatch.setattr(publisher, "stage", lambda *args: None)
    monkeypatch.setattr(publisher, "verified_draft", lambda *args: {"assets": []})
    with pytest.raises(RuntimeError, match="missing files"):
        publisher.main()

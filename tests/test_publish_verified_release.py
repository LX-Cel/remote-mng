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


@pytest.mark.parametrize(("platform", "installer_suffix", "shared"), [
    ("windows", "exe", []),
    ("linux", "run", ["remote_mng-1.2.3-py3-none-any.whl", "remote-mng-1.2.3-skill.zip", "remote-mng-1.2.3-vscode.vsix"]),
])
def test_publisher_keeps_existing_platform_asset_names(publisher, platform, installer_suffix, shared):
    prefix = f"remote-mng-1.2.3-{platform}-x86_64"
    assert publisher.packages("1.2.3", platform) == [
        prefix + ".zip", prefix + f"-setup.{installer_suffix}", prefix + ".release.json", *shared,
    ]


def test_vscode_publication_requires_a_complete_pair_starting_with_042(publisher, remote_release, tmp_path):
    for tag in ("v0.41.3", "v0.42.0"):
        names = {name for _, group in publisher.directories(tmp_path, tag) for name in group}
        vsix = f"remote-mng-{tag[1:]}-vscode.vsix"
        assert (vsix in names) == (tag == "v0.42.0")
        record = {"size": 4, "digest": "sha256:" + "a" * 64}
        assets = {item: record for name in names for item in (name, name + ".sha256")}
        receipt = {"tag": tag, "commit": remote_release["commit"], "assets": assets}
        remote_release["release"] = {
            "databaseId": 11, "tagName": tag, "targetCommitish": "main", "isDraft": False,
            "assets": [{"name": name, "state": "uploaded", **record} for name in assets],
        }
        assert publisher.verify_publication(receipt)["status"] == "published"
        if tag == "v0.42.0":
            for item in (vsix, vsix + ".sha256"):
                assets.pop(item)
                with pytest.raises(ValueError, match="Invalid release input"):
                    publisher.verify_publication(receipt)
    assert remote_release["writes"] == []


@pytest.mark.parametrize("tag", ["v0.33.0", "v0.33.1"])
def test_only_historical_receipts_can_omit_the_project_skill(publisher, tag, remote_release, tmp_path):
    names = {name for _, group in publisher.directories(tmp_path, tag) for name in group}
    skill = f"remote-mng-{tag[1:]}-skill.zip"
    names.remove(skill)
    record = {"size": 4, "digest": "sha256:" + "a" * 64}
    assets = {item: record for name in names for item in (name, name + ".sha256")}
    receipt = {"tag": tag, "commit": remote_release["commit"], "assets": assets}
    remote_release["release"] = {
        "databaseId": 11, "tagName": tag, "targetCommitish": "main", "isDraft": False,
        "assets": [{"name": name, "state": "uploaded", **record} for name in assets],
    }
    if tag == "v0.33.0":
        assert publisher.verify_publication(receipt)["status"] == "published"
        assets[skill + ".sha256"] = record  # never permit a partial pair
    with pytest.raises(ValueError, match="Invalid release input"):
        publisher.verify_publication(receipt)
    assert remote_release["writes"] == []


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


@pytest.fixture
def verified_handoffs(publisher, monkeypatch, tmp_path):
    import release_handoff

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(release_handoff, "ROOT", tmp_path)
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "1.2.3"\n', encoding="utf-8")
    (tmp_path / "scripts").mkdir()
    for script in publisher.BOOTSTRAPS:
        script.write_text("installer launcher", encoding="utf-8")
    build = tmp_path / "dist" / "release"
    build.mkdir(parents=True)
    seals = {}
    for platform in ("linux", "windows"):
        (build / "build-result.json").write_text(
            json.dumps({"version": "1.2.3", "platform": f"{platform}-x86_64"}), encoding="utf-8"
        )
        for name in publisher.packages("1.2.3", platform):
            (build / name).write_bytes(f"verified {name}".encode())
        seals[platform] = release_handoff.pack(platform)
    return tmp_path / "dist" / "handoff", seals


@pytest.fixture
def remote_release(publisher, monkeypatch):
    state = {
        "release": None,
        "commit": "a" * 40,
        "writes": [],
        "interrupt_before_publish": False,
        "interrupt_after_publish": False,
    }

    def gh(*args):
        if args[:2] == ("api", "--paginate"):
            return json.dumps([[{"tag_name": "v1.2.3"}] if state["release"] else []])
        if args[0] == "api":
            return state["commit"]
        if args[:2] == ("release", "view"):
            return json.dumps(state["release"])
        state["writes"].append(args[1])
        if args[:2] == ("release", "create"):
            state["release"] = {"databaseId": 42, "tagName": "v1.2.3", "targetCommitish": "main",
                                "isDraft": True, "assets": []}
        elif args[:2] == ("release", "upload"):
            for path in args[3:]:
                state["release"]["assets"].append({"name": path.name, "state": "uploaded",
                                                  **publisher.asset_record(path)})
        elif args[:2] == ("release", "edit"):
            if state["interrupt_before_publish"]:
                raise subprocess.CalledProcessError(1, list(args))
            state["release"]["isDraft"] = False
            if state["interrupt_after_publish"]:
                raise subprocess.CalledProcessError(1, list(args))
        else:
            pytest.fail(f"Unexpected GitHub operation: {args!r}")
        return ""

    monkeypatch.setattr(publisher, "gh", gh)
    return state


@pytest.mark.parametrize("preview", [True, False])
def test_publish_handoff_clears_only_its_verified_staging(
    publisher, verified_handoffs, remote_release, tmp_path, preview,
):
    archives, seals = verified_handoffs
    result = publisher.publish_handoff(tmp_path, "v1.2.3", remote_release["commit"], archives, seals,
                                       cleanup_preview=preview)
    assert result["publication"]["status"] == "published"
    assert {"remote-mng-1.2.3-vscode.vsix", "remote-mng-1.2.3-vscode.vsix.sha256"} <= set(result["publication"]["assets"])
    assert {"remote-mng-1.2.3-skill.zip", "remote-mng-1.2.3-skill.zip.sha256"} <= set(result["publication"]["assets"])
    cleanup = result["cleanup"]
    assert cleanup["state"] == ("preview" if preview else "cleaned")
    assert cleanup["targets"] == ["scratch"]
    evidence = Path(cleanup["evidence"])
    scratch = evidence.parent / "scratch"
    assert scratch.exists() == preview
    assert (evidence / "publication.json").is_file()
    assert len(list(evidence.glob("*.sha256"))) == len(result["publication"]["assets"]) // 2
    assert len(list(evidence.glob("*.release.json"))) == 2
    assert all((archives / platform / "packages.zip").is_file() for platform in seals)

    if preview:
        remote_release["release"]["isDraft"] = True
        report = publisher.recover_publications(tmp_path)
        assert report[0]["reason"] == "publication_unconfirmed"
        assert scratch.is_dir()
        remote_release["release"]["isDraft"] = False
        staged = scratch / "linux" / publisher.packages("1.2.3", "linux")[0]
        original = staged.read_bytes()
        staged.write_bytes(b"unique local replacement")
        report = publisher.recover_publications(tmp_path)
        assert report[0]["reason"] == "publication_unconfirmed"
        assert staged.read_bytes() == b"unique local replacement"
        staged.write_bytes(original)

    # Reopening an already published release checks the sealed inputs against
    # GitHub again and performs no additional release writes.
    writes = list(remote_release["writes"])
    repeated = publisher.publish_handoff(tmp_path, "v1.2.3", remote_release["commit"], archives, seals)
    assert repeated["cleanup"]["state"] == "cleaned"
    assert not scratch.exists()
    assert remote_release["writes"] == writes


def test_recover_interrupted_publication_requires_exact_official_assets(
    publisher, verified_handoffs, remote_release, tmp_path,
):
    archives, seals = verified_handoffs
    remote_release["interrupt_after_publish"] = True
    with pytest.raises(subprocess.CalledProcessError):
        publisher.publish_handoff(tmp_path, "v1.2.3", remote_release["commit"], archives, seals)
    run = next((tmp_path / ".test-state" / "managed-runs").iterdir())
    assert (run / "scratch" / "linux").is_dir()
    assert (run / "evidence" / "release-inputs.json").is_file()
    assert not (run / "evidence" / "publication.json").exists()

    asset = remote_release["release"]["assets"][0]
    original_size = asset["size"]
    asset["size"] += 1
    assert publisher.recover_publications(tmp_path)[0]["reason"] == "publication_unconfirmed"
    assert (run / "scratch").exists()
    asset["size"] = original_size

    preview = publisher.recover_publications(tmp_path, preview=True)[0]
    assert preview["reason"] == "published_release_needs_evidence_finalization"
    assert (run / "scratch").exists()
    assert not (run / "evidence" / "publication.json").exists()
    assert publisher.recover_publications(tmp_path)[0]["state"] == "cleaned"
    assert not (run / "scratch").exists()
    assert (run / "evidence" / "publication.json").is_file()
    assert remote_release["writes"].count("edit") == 1


def test_retry_after_unpublished_failure_reclaims_both_verified_copies(
    publisher, verified_handoffs, remote_release, tmp_path,
):
    archives, seals = verified_handoffs
    remote_release["interrupt_before_publish"] = True
    with pytest.raises(subprocess.CalledProcessError):
        publisher.publish_handoff(tmp_path, "v1.2.3", remote_release["commit"], archives, seals)
    prior = next((tmp_path / ".test-state" / "managed-runs").iterdir())
    assert publisher.recover_publications(tmp_path)[0]["reason"] == "publication_unconfirmed"
    assert (prior / "scratch" / "windows").is_dir()

    remote_release["interrupt_before_publish"] = False
    result = publisher.publish_handoff(tmp_path, "v1.2.3", remote_release["commit"], archives, seals)
    assert result["cleanup"]["state"] == "cleaned"
    assert result["recovered"][0]["state"] == "cleaned"
    assert not (prior / "scratch").exists()
    assert (prior / "evidence" / "publication.json").is_file()

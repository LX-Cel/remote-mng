"""Published ZIP assets must supply the size and digest used by the real worker smoke."""
import hashlib
import json
from pathlib import Path

import pytest

from remote_mng import distribution
from test_distribution import artifact


@pytest.fixture
def published(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import smoke_published_windows_worker as worker

    # Exercise actual manifest extraction on every CI host using a Windows ZIP.
    monkeypatch.setattr(distribution, "platform_tag", lambda: "windows-x86_64")
    releases = {}
    for version in ("1.0.0", "1.1.0"):
        archive, digest = artifact(tmp_path, version, platform="windows-x86_64")
        name = f"remote-mng-{version}-windows-x86_64.zip"
        data = archive.read_bytes()
        releases["v" + version] = {
            "asset": {"name": name, "size": len(data), "digest": "sha256:" + digest},
            "files": {name: data, name + ".sha256": f"{digest}  {name}\n".encode("ascii")},
        }

    def gh(command, action, tag, *args):
        assert command == "release"
        release = releases[tag]
        if action == "view":
            assert args == ("--json", "assets")
            return json.dumps({"assets": [release["asset"]]})
        assert action == "download"
        directory = Path(args[args.index("--dir") + 1])
        for index, option in enumerate(args):
            if option == "--pattern":
                name = args[index + 1]
                (directory / name).write_bytes(release["files"][name])
        return ""

    monkeypatch.setattr(worker, "gh", gh)
    return worker, releases


def test_staged_current_and_previous_match_their_published_zip(tmp_path, published):
    worker, releases = published
    for role, tag in (("previous", "v1.0.0"), ("current", "v1.1.0")):
        stage = tmp_path / role
        result = worker.stage(stage, tag, unpack=role == "current")
        build = json.loads(result.read_text(encoding="utf-8"))
        archive = Path(build["artifact"])
        published_asset = releases[tag]["asset"]
        assert archive == stage / published_asset["name"]
        assert build["version"] == tag[1:] and build["platform"] == "windows-x86_64"
        assert build["bytes"] == archive.stat().st_size == published_asset["size"]
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        assert build["sha256"] == digest and published_asset["digest"] == "sha256:" + digest
        executable = stage / "onedir" / "rmg" / "rmg.exe"
        if role == "current":
            assert executable.read_bytes() == b"fake executable " + tag[1:].encode()
        else:
            assert not executable.exists()


@pytest.mark.parametrize("unpack", [False, True], ids=["previous", "current"])
@pytest.mark.parametrize("mismatch", ["size", "published_digest", "sidecar_digest"])
def test_stale_release_metadata_rejected_before_build_result(tmp_path, published, mismatch, unpack):
    worker, releases = published
    previous, selected = releases["v1.0.0"]["asset"], releases["v1.1.0"]
    asset = selected["asset"]
    assert asset["digest"] != previous["digest"]
    if mismatch == "size":
        asset["size"] += 1
    elif mismatch == "published_digest":
        asset["digest"] = previous["digest"]
    else:
        name = asset["name"]
        old_digest = previous["digest"].removeprefix("sha256:")
        selected["files"][name + ".sha256"] = f"{old_digest}  {name}\n".encode("ascii")
    stage = tmp_path / "rejected"
    with pytest.raises(ValueError):
        worker.stage(stage, "v1.1.0", unpack=unpack)
    assert not (stage / "build-result.json").exists()
    assert not (stage / "onedir").exists()

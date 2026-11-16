"""The publisher receives only the assets sealed by the associated build job."""
import hashlib
import json
from pathlib import Path
import stat
import sys
import warnings
import zipfile

import pytest


@pytest.fixture
def handoff(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import release_handoff
    monkeypatch.chdir(tmp_path)
    return release_handoff


def build(mod, platform):
    release = Path("dist/release")
    release.mkdir(parents=True)
    version = mod.source_version()
    (release / "build-result.json").write_text(json.dumps({"version": version, "platform": platform + "-x86_64"}))
    files = {}
    for name in mod.packages(version, platform):
        data = b"fixture release payload " + name.encode("ascii")
        files[name] = data
        (release / name).write_bytes(data)
        if not name.endswith(".release.json"):
            (release / (name + ".sha256")).write_bytes(mod.checksum(hashlib.sha256(data).hexdigest(), name).replace(b"\n", b"\r\n"))
    return files


@pytest.mark.parametrize("platform", ["linux", "windows"])
def test_roundtrip_handoff_uses_matrix_output_and_preserves_exact_bytes(handoff, platform, monkeypatch):
    files = build(handoff, platform)
    output = Path("actions-output")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(sys, "argv", ["release_handoff.py", "pack", "--platform", platform])
    handoff.main()
    bundle = Path("dist/handoff") / platform / "packages.zip"
    digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
    assert output.read_text().splitlines() == [platform + "_digest=" + digest]
    monkeypatch.setenv("EXPECTED_DIGEST", digest)
    monkeypatch.setattr(sys, "argv", ["release_handoff.py", "verify", "--platform", platform])
    handoff.main()
    dest = Path("dist") / platform
    assert set(p.name for p in dest.iterdir()) == set(files) | {name + ".sha256" for name in files}
    for name, payload in files.items():
        assert (dest / name).read_bytes() == payload
        assert (dest / (name + ".sha256")).read_bytes() == handoff.checksum(hashlib.sha256(payload).hexdigest(), name)


def test_pack_refuses_changed_sidecar_or_build_identity(handoff):
    files = build(handoff, "linux")
    with pytest.raises(ValueError, match="identity"):
        handoff.pack("windows")
    name = next(iter(files))
    (Path("dist/release") / name).write_bytes(b"changed")
    with pytest.raises(ValueError, match="Build sidecar"):
        handoff.pack("linux")
    assert not Path("dist/handoff/linux/packages.zip").exists()


@pytest.mark.parametrize("expected", [None, "", "0" * 63, "x" * 64, "0" * 64])
def test_digest_must_be_an_independent_sha256(handoff, expected):
    build(handoff, "windows")
    handoff.pack("windows")
    with pytest.raises(ValueError, match="EXPECTED_DIGEST|build job"):
        handoff.verify("windows", expected)
    assert not Path("dist/windows").exists()


@pytest.mark.parametrize("case", ["missing", "extra", "traversal", "duplicate", "link", "empty", "compressed", "payload", "sidecar"])
def test_malformed_bundle_with_valid_outer_hash_is_rejected_before_publication(handoff, case):
    names = list(build(handoff, "linux"))
    handoff.pack("linux")
    sealed = Path("dist/handoff/linux/packages.zip")
    with zipfile.ZipFile(sealed) as archive:
        entries = [(info, archive.read(info)) for info in archive.infolist()]
    with zipfile.ZipFile(sealed, "w") as archive, warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Duplicate name:", category=UserWarning)
        for info, data in entries:
            if info.filename == names[0]:
                if case == "missing":
                    continue
                if case == "extra":
                    archive.writestr("other", data)
                if case == "duplicate":
                    archive.writestr(info.filename, data)
                if case == "traversal":
                    info = zipfile.ZipInfo("../outside")
                if case == "link":
                    info.external_attr = (stat.S_IFLNK | 0o777) << 16
                if case == "empty":
                    data = b""
                if case == "compressed":
                    info.compress_type = zipfile.ZIP_DEFLATED
                if case == "payload":
                    data += b"changed"
            if case == "sidecar" and info.filename == names[0] + ".sha256":
                data = b"0" * 64 + b"  " + names[0].encode("ascii") + b"\n"
            archive.writestr(info, data)
    digest = hashlib.sha256(sealed.read_bytes()).hexdigest()
    with pytest.raises(ValueError):
        handoff.verify("linux", digest)
    assert not Path("dist/linux").exists() and not Path("dist/outside").exists()


def test_total_size_is_bounded_for_both_producer_and_consumer(handoff, monkeypatch):
    build(handoff, "linux")
    digest = handoff.pack("linux")
    monkeypatch.setattr(handoff, "MAX_TOTAL", 100)
    with pytest.raises(ValueError, match="size bounds"):
        handoff.verify("linux", digest)
    with pytest.raises(ValueError, match="size bounds"):
        handoff.pack("linux")
    assert not Path("dist/linux").exists()

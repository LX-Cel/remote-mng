import json
import re
from pathlib import Path

import pytest

from remote_mng import __version__


def test_current_install_guides_link_installers_standalone_skill_and_checksums():
    root = Path(__file__).resolve().parents[1]
    for file in ("README.md", "docs/distribution.md"):
        guide = (root / file).read_text(encoding="utf-8").split("## ", 2)
        opening = "".join(guide[:2])
        urls = re.findall(r"https://github\.com/LX-Cel/remote-mng/releases/download/[^)\s]+", opening)
        assert set(urls) == {
            f"https://github.com/LX-Cel/remote-mng/releases/download/v{__version__}/remote-mng-{__version__}-{suffix}{checksum}"
            for suffix in ("windows-x86_64-setup.exe", "linux-x86_64-setup.run", "skill.zip", "vscode.vsix")
            for checksum in ("", ".sha256")
        }
        assert "glibc" in opening and "2.39" in opening
    workflow = (root / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert "os: [ubuntu-24.04, windows-latest]" in workflow


def test_vsix_requires_the_same_editor_identity_and_version_as_the_manager(monkeypatch):
    root = Path(__file__).resolve().parents[1] / "extensions/vscode"
    monkeypatch.syspath_prepend(str(root / "test"))
    from verify_vsix import check_versions

    manifest = json.loads((root / "package.json").read_text(encoding="utf-8"))
    xml = (f'<PackageManifest><Metadata><Identity Id="remote-mng" Publisher="remote-mng" Version="{__version__}"/>'
           '</Metadata></PackageManifest>')
    check_versions(root, manifest, xml)
    with pytest.raises(ValueError, match="version"):
        check_versions(root, {**manifest, "version": "0.0.0"}, xml)
    for altered in (xml.replace(__version__, "0.0.0"), xml.replace("remote-mng", "another"),
                    xml.replace("Identity ", "Other ")):
        with pytest.raises(ValueError, match="identity"):
            check_versions(root, manifest, altered)


def test_vsix_revision_marker_is_bound_to_the_source_checkout(monkeypatch):
    root = Path(__file__).resolve().parents[1] / "extensions/vscode"
    monkeypatch.syspath_prepend(str(root / "test"))
    import verify_vsix

    monkeypatch.setattr(verify_vsix.subprocess, "check_output", lambda *a, **k: "1" * 40 + "\n")
    marker = {"apiVersion": 1, "revision": "1" * 40}
    verify_vsix.check_revision(json.dumps(marker), root)
    for change in ({"revision": "2" * 40}, {"apiVersion": True}, {"apiVersion": 2}):
        with pytest.raises(ValueError, match="revision"):
            verify_vsix.check_revision(json.dumps({**marker, **change}), root)

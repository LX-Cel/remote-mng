import re
from pathlib import Path

from remote_mng import __version__


def test_current_install_guides_link_installers_standalone_skill_and_checksums():
    root = Path(__file__).resolve().parents[1]
    for file in ("README.md", "docs/distribution.md"):
        guide = (root / file).read_text(encoding="utf-8").split("## ", 2)
        opening = "".join(guide[:2])
        urls = re.findall(r"https://github\.com/LX-Cel/remote-mng/releases/download/[^)\s]+", opening)
        assert set(urls) == {
            f"https://github.com/LX-Cel/remote-mng/releases/download/v{__version__}/remote-mng-{__version__}-{suffix}{checksum}"
            for suffix in ("windows-x86_64-setup.exe", "linux-x86_64-setup.run", "skill.zip")
            for checksum in ("", ".sha256")
        }
        assert "glibc" in opening and "2.39" in opening
    workflow = (root / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert "os: [ubuntu-24.04, windows-latest]" in workflow

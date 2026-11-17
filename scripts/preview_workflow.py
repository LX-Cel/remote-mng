"""Open the checklist prototype in its own manager and working directory."""

import json
import os
import subprocess
import sys
import webbrowser
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


def main():
    root = Path(__file__).resolve().parents[1]
    home = root / ".test-state" / "preview-home"
    raw = subprocess.check_output(
        [sys.executable, "-m", "remote_mng", "--home", str(home), "--json", "ui", "--no-open"],
        cwd=root,
        env={**os.environ, "RMG_HOME": str(home), "CLAUDE_CONFIG_DIR": str(home.parent / "preview-claude")},
    )
    address = urlsplit(json.loads(raw)["url"])
    if address.scheme != "http" or address.hostname != "127.0.0.1" or address.path != "/ui/":
        raise SystemExit("Unexpected local preview address")
    url = urlunsplit(address._replace(query="view=operations"))
    if not webbrowser.open(url):
        raise SystemExit("Could not open the preview in the default browser")


if __name__ == "__main__":
    main()

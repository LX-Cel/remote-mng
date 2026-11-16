"""Write the non-secret build inputs alongside smoke results for a released tag."""
import hashlib
from importlib import metadata
import json
import os
import platform
from pathlib import Path
import subprocess
import sys


def main():
    directory = Path("dist/release")
    build = json.loads((directory / "build-result.json").read_text(encoding="utf-8"))
    info = {"version": build["version"], "commit": os.environ["GITHUB_SHA"], "platform": build["platform"],
            "python": sys.version, "system": platform.platform(),
            "runner_image": os.environ.get("ImageOS"), "runner_image_version": os.environ.get("ImageVersion"),
            "uv": subprocess.check_output(["uv", "--version"], text=True).strip(),
            "lock_sha256": hashlib.sha256(Path("uv.lock").read_bytes()).hexdigest(),
            "packages": dict(sorted((d.metadata["Name"], d.version) for d in metadata.distributions()))}
    (directory / "build-environment.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: info[key] for key in ("version", "commit", "platform", "uv", "lock_sha256")}))


if __name__ == "__main__":
    main()

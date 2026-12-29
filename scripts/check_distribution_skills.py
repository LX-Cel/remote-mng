"""Check every generated launcher shape. Do not fetch assets or invoke a Skill."""
from pathlib import Path
import subprocess
import tempfile

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from remote_mng.channels.skill_templates import personalize
from remote_mng.channels.source import public_key
from remote_mng.skill_install import _project_files, _source_files


def main():
    key = public_key(Ed25519PrivateKey.generate())
    sources = {"local": "file:///var/tmp/release%20files", "static": "https://example.invalid/releases",
               "windows": "file:///D:/release%20files", "github": "github:example/sample", "offline": "offline"}
    with tempfile.TemporaryDirectory() as workspace:
        for kind, source in sources.items():
            for pinned in (False, True):
                profile = {"id": "sample", "version": "1.2.3", "source": source, "publicKey": key}
                digests = {"windows-x86_64": "a" * 64, "linux-x86_64": "b" * 64} if pinned else None
                templates = _source_files()
                personalize(templates, profile, digests)
                files, _ = _project_files(templates=templates, package_version=profile["version"], profile=profile)
                path = Path(workspace) / (kind + ("-pinned" if pinned else "-exported"))
                path.mkdir()
                for name, content in files.items():
                    if name.endswith(".sh"):
                        script = path / Path(name).name
                        script.write_bytes(content)
                        subprocess.run(["bash", "-n", script], check=True)
                scripts = sorted(path.glob("*.sh"))
                if len(scripts) != 5:
                    raise ValueError("Missing distribution Skill scripts")
                subprocess.run(["shellcheck", *scripts], check=True)
                subprocess.run(["shfmt", "-i", "4", "-ci", "-sr", "-d", *scripts], check=True)
                print("Checked", path.name)


if __name__ == "__main__":
    main()

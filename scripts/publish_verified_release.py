"""Stage only distribution files in a draft Release and publish after both platform checks."""
import argparse
import hashlib
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import re
import shutil
import subprocess


def _release_assets():
    # Handoff verification and publication run in the pristine checkout with
    # standard Python. Use the exact source being published without a package install.
    path = Path(__file__).resolve().parents[1] / "src/remote_mng/release_assets.py"
    spec = spec_from_file_location("release_asset_names", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_ASSETS = _release_assets()


def gh(*args):
    return subprocess.check_output(["gh", *map(str, args)], text=True, encoding="utf-8").strip()


def packages(version, platform):
    target = f"{platform}-x86_64"
    names = [_ASSETS.standalone_archive_name(version, target), _ASSETS.offline_installer_name(version, target),
             _ASSETS.standalone_metadata_name(version, target)]
    if platform == "linux":
        names.append(_ASSETS.source_wheel_name(version))
    return names


def verified_draft(tag, commit):
    result = json.loads(gh("release", "view", tag, "--json", "databaseId,tagName,targetCommitish,isDraft,assets"))
    # GitHub may retain the default branch as targetCommitish for a pre-existing tag.
    tagged_commit = gh("api", f"repos/{{owner}}/{{repo}}/commits/{tag}", "--jq", ".sha")
    target = result["targetCommitish"]
    if (not result["isDraft"] or result["tagName"] != tag or tagged_commit != commit
            or (re.fullmatch(r"[0-9a-f]{40}", target) and target != commit)):
        raise RuntimeError("Expected an unpublished draft for this exact commit")
    return result


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def stage(tag, commit, directory, names):
    draft = verified_draft(tag, commit)
    existing = {entry["name"]: entry for entry in draft["assets"]}
    files = []
    for name in names:
        path = directory / name
        checksum = path.with_name(name + ".sha256")
        value = digest(path)
        if checksum.exists() and checksum.read_text(encoding="utf-8-sig").split()[0] != value:
            raise ValueError(f"Checksum disagrees with {name}")
        checksum.write_text(f"{value}  {name}\n", encoding="ascii", newline="\n")
        files.extend([path, checksum])
    pending = []
    for file in files:
        found = existing.get(file.name)
        if found is None:
            pending.append(file)
        elif found["digest"] != "sha256:" + digest(file) or found["size"] != file.stat().st_size:
            raise RuntimeError(f"Draft contains different bytes for {file.name}; inspect the draft before retrying")
    if pending:
        gh("release", "upload", tag, *pending)
    remote = {a["name"]: a for a in verified_draft(tag, commit)["assets"]}
    for file in files:
        asset = remote[file.name]
        if asset["state"] != "uploaded" or asset["digest"] != "sha256:" + digest(file) or asset["size"] != file.stat().st_size:
            raise RuntimeError(f"GitHub did not confirm {file.name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "stage", "publish"])
    parser.add_argument("--platform", choices=["windows", "linux"])
    parser.add_argument("--directory", type=Path, default=Path("dist/release"))
    args = parser.parse_args()
    tag, commit = os.environ["RELEASE_TAG"], os.environ["GITHUB_SHA"]
    if not re.fullmatch(r"v\d+\.\d+\.\d+", tag) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("Expected a version tag and full commit")
    version = tag[1:]
    if args.action == "prepare":
        # The API list includes drafts for a caller with repository write access.
        candidates = json.loads(gh("api", "--paginate", "--slurp", "repos/{owner}/{repo}/releases?per_page=100"))
        if not any(r["tag_name"] == tag for page in candidates for r in page):
            flags = ["--prerelease"] if tag.startswith("v0.") else []
            gh("release", "create", tag, "--verify-tag", "--draft", "--target", commit, *flags,
               "--title", tag, "--notes-file", f"docs/releases/{tag}.md")
        verified_draft(tag, commit)
    elif args.action == "stage":
        if not args.platform:
            parser.error("stage requires --platform")
        stage(tag, commit, args.directory, packages(version, args.platform))
    else:
        scripts = [Path(n) for n in ("scripts/install-release.sh", "scripts/install-release.ps1", "install.sh", "install.ps1")]
        directory = Path("dist/release-bootstrap")
        directory.mkdir(parents=True, exist_ok=True)
        for path in scripts:
            shutil.copyfile(path, directory / path.name)
        stage(tag, commit, directory, [p.name for p in scripts])
        names = packages(version, "windows") + packages(version, "linux") + [p.name for p in scripts]
        expected = set(names) | {name + ".sha256" for name in names}
        if {a["name"] for a in verified_draft(tag, commit)["assets"]} != expected:
            raise RuntimeError("Unexpected or missing files in the draft release")
        gh("release", "edit", tag, "--draft=false")


if __name__ == "__main__":
    main()

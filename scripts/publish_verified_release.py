"""Stage only distribution files in a draft Release and publish after both platform checks."""
import argparse
import hashlib
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile


def _release_assets():
    # Handoff verification and publication run in the pristine checkout with
    # standard Python. Use the exact source being published without a package install.
    path = Path(__file__).resolve().parents[1] / "src/remote_mng/release_assets.py"
    spec = spec_from_file_location("release_asset_names", path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_ASSETS = _release_assets()
ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAPS = (
    Path("scripts/install-release.sh"),
    Path("scripts/install-release.ps1"),
    Path("install.sh"),
    Path("install.ps1"),
)


def gh(*args):
    return subprocess.check_output(["gh", *map(str, args)], text=True, encoding="utf-8").strip()


def packages(version, platform):
    target = f"{platform}-x86_64"
    names = [_ASSETS.standalone_archive_name(version, target), _ASSETS.offline_installer_name(version, target),
             _ASSETS.standalone_metadata_name(version, target)]
    if platform == "linux":
        names.extend((_ASSETS.source_wheel_name(version), _ASSETS.project_skill_archive_name(version)))
        # Earlier tags have no editor package in their publication receipts.
        if tuple(map(int, version.split("."))) >= (0, 42, 0):
            names.append(_ASSETS.vscode_extension_name(version))
    return names


def verified_release(tag, commit, *, draft):
    result = json.loads(gh("release", "view", tag, "--json", "databaseId,tagName,targetCommitish,isDraft,assets"))
    # GitHub may retain the default branch as targetCommitish for a pre-existing tag.
    tagged_commit = gh("api", f"repos/{{owner}}/{{repo}}/commits/{tag}", "--jq", ".sha")
    target = result["targetCommitish"]
    if ((draft is not None and result["isDraft"] != draft)
            or result["tagName"] != tag or tagged_commit != commit
            or (re.fullmatch(r"[0-9a-f]{40}", target) and target != commit)):
        phase = {True: "an unpublished draft", False: "a published release", None: "a release"}[draft]
        raise RuntimeError(f"Expected {phase} for this exact commit")
    return result


def verified_draft(tag, commit):
    return verified_release(tag, commit, draft=True)


def digest(path):
    with path.open("rb") as asset:
        return hashlib.file_digest(asset, "sha256").hexdigest()


def release_files(directory, names):
    files = []
    for name in names:
        path = directory / name
        checksum = path.with_name(name + ".sha256")
        value = digest(path)
        if checksum.exists() and checksum.read_text(encoding="utf-8-sig").split()[0] != value:
            raise ValueError(f"Checksum disagrees with {name}")
        checksum.write_text(f"{value}  {name}\n", encoding="ascii", newline="\n")
        files.extend([path, checksum])
    return files


def stage(tag, commit, directory, names):
    draft = verified_draft(tag, commit)
    existing = {entry["name"]: entry for entry in draft["assets"]}
    files = release_files(directory, names)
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


def prepare_release(tag, commit, *, draft=True):
    # The API list includes drafts for a caller with repository write access.
    candidates = json.loads(gh("api", "--paginate", "--slurp", "repos/{owner}/{repo}/releases?per_page=100"))
    if not any(row["tag_name"] == tag for page in candidates for row in page):
        flags = ["--prerelease"] if tag.startswith("v0.") else []
        gh("release", "create", tag, "--verify-tag", "--draft", "--target", commit, *flags,
           "--title", tag, "--notes-file", f"docs/releases/{tag}.md")
    return verified_release(tag, commit, draft=draft)


def directories(scratch, tag, *, receipt_assets=None):
    linux = packages(tag[1:], "linux")
    # Only historical cleanup receipts may lack the separately downloadable Skill.
    # New builds, handoffs and publication inputs always require the full set.
    skill = _ASSETS.project_skill_archive_name(tag[1:])
    if (isinstance(receipt_assets, dict) and skill not in receipt_assets
            and tuple(map(int, tag[1:].split("."))) <= (0, 33, 0)):
        linux.remove(skill)
    return (
        (scratch / "linux", linux),
        (scratch / "windows", packages(tag[1:], "windows")),
        (scratch / "bootstrap", [path.name for path in BOOTSTRAPS]),
    )


def regular_info(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError(f"Expected a regular release file: {path.name}")
    return info


def asset_record(path):
    info = regular_info(path)
    return {"size": info.st_size, "digest": "sha256:" + digest(path)}


def ensure_release_assets(release, expected):
    assets = {row["name"]: row for row in release["assets"]}
    if len(assets) != len(release["assets"]) or set(assets) != set(expected):
        raise RuntimeError("Unexpected or missing files in the release")
    for name, record in expected.items():
        actual = assets[name]
        if actual["state"] != "uploaded" or any(actual.get(key) != value for key, value in record.items()):
            raise RuntimeError(f"Release asset differs from the validated file: {name}")


def save_receipt(path, record):
    handle = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", delete=False,
                                         dir=path.parent, prefix=".publication-")
    temporary = Path(handle.name)
    try:
        with handle:
            json.dump(record, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def read_receipt(path):
    info = regular_info(path)
    if info.st_nlink != 1:
        raise ValueError(f"Unexpected linked release receipt: {path.name}")
    with path.open(encoding="utf-8") as handle:
        opened = os.fstat(handle.fileno())
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            raise ValueError(f"Release receipt changed while opening: {path.name}")
        return json.load(handle)


def verify_publication(inputs):
    if not isinstance(inputs, dict) or set(inputs) != {"tag", "commit", "assets"}:
        raise ValueError("Invalid release input receipt")
    tag, commit, expected = inputs["tag"], inputs["commit"], inputs["assets"]
    if tag == "v0.10.4" or not release_identity(tag, commit):
        raise ValueError("Managed cleanup requires an eligible release identity")
    expected_names = {
        asset for _, names in directories(Path(), tag, receipt_assets=expected)
        for name in names for asset in (name, name + ".sha256")
    }
    if not isinstance(expected, dict) or set(expected) != expected_names or not all(
        isinstance(record, dict) and set(record) == {"size", "digest"}
        and type(record["size"]) is int and record["size"] > 0
        and isinstance(record["digest"], str) and re.fullmatch(r"sha256:[0-9a-f]{64}", record["digest"])
        for record in expected.values()
    ):
        raise ValueError("Invalid release input receipt")
    published = verified_release(tag, commit, draft=False)
    ensure_release_assets(published, expected)
    return {**inputs, "release_id": published.get("databaseId"), "status": "published"}


def verify_staged_duplicates(run, publication):
    stages = {directory: set(names) | {name + ".sha256" for name in names}
              for directory, names in directories(run.scratch, publication["tag"], receipt_assets=publication["assets"])}
    if not run.scratch.exists():
        return
    for directory in run.scratch.iterdir():
        info = directory.lstat()
        if (directory not in stages or not stat.S_ISDIR(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError(f"Unverified release staging entry: {directory.name}")
        for file in directory.iterdir():
            if file.name not in stages[directory] or asset_record(file) != publication["assets"][file.name]:
                raise ValueError(f"Staged release file differs from the published copy: {file.name}")


def preserve_release_metadata(run, publication):
    for directory, names in directories(run.scratch, publication["tag"], receipt_assets=publication["assets"]):
        try:
            info = directory.lstat()
        except FileNotFoundError:
            pass
        else:
            if (not stat.S_ISDIR(info.st_mode)
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise ValueError(f"Expected a regular staging directory: {directory.name}")
        for name in names:
            metadata = [name + ".sha256"]
            if name.endswith(".release.json"):
                metadata.append(name)
            for leaf in metadata:
                source, archived = directory / leaf, run.evidence / leaf
                expected = publication["assets"][leaf]
                if (archived.exists() or archived.is_symlink()) and asset_record(archived) != expected:
                    raise RuntimeError(f"Archived release metadata changed: {leaf}")
                if source.exists() or source.is_symlink():
                    if asset_record(source) != expected:
                        raise RuntimeError(f"Staged release metadata changed: {leaf}")
                    source.replace(archived)
                elif not archived.is_file():
                    raise RuntimeError(f"Release metadata is missing: {leaf}")
    save_receipt(run.evidence / "publication.json", publication)


def recover_publications(root, *, preview=False):
    from managed_run import ManagedRun, recover

    # Published assets can change between a successful preview and a retry.
    # Use the shared inventory only for read-only inspection, then recheck
    # official assets under the exact release run's lock before reclamation.
    report = recover(root, preview=True, kind="release")
    for entry in report:
        if entry["state"] != "preview" and entry.get("reason") != "unfinished":
            continue
        try:
            with ManagedRun.open(root, entry["run_id"], kind="release") as run:
                publication = verify_publication(read_receipt(run.evidence / "release-inputs.json"))
                verify_staged_duplicates(run, publication)
                receipt = run.evidence / "publication.json"
                try:
                    saved = read_receipt(receipt)
                except FileNotFoundError:
                    saved = None
                if saved is not None and saved != publication:
                    raise ValueError("Publication receipt differs from the current official release")
                if preview:
                    if saved is None:
                        entry["reason"] = "published_release_needs_evidence_finalization"
                    continue
                if saved is None:
                    preserve_release_metadata(run, publication)
                finished = run.finish(outcome="recovered-publication")
                entry.clear()
                entry.update(finished)
        except (ValueError, KeyError, OSError, RuntimeError, subprocess.CalledProcessError) as exc:
            # The staged files are still the only recovery input if publishing
            # or preserving evidence cannot be verified.
            entry.update(state="skipped", reason="publication_unconfirmed", errors=[str(exc)])
    return report


def publish_handoff(root, tag, commit, archives, seals, *, cleanup_preview=False):
    from managed_run import ManagedRun
    from release_handoff import verify

    if tag == "v0.10.4" or not release_identity(tag, commit) or set(seals) != {"linux", "windows"}:
        raise ValueError("Managed publication requires an eligible release and both platforms")
    with ManagedRun.create(root, "release") as run:
        for platform, expected_digest in seals.items():
            verify(platform, expected_digest, sealed=archives / platform / "packages.zip",
                   destination=run.scratch / platform)
        bootstrap = run.scratch / "bootstrap"
        bootstrap.mkdir()
        for script in BOOTSTRAPS:
            shutil.copyfile(root / script, bootstrap / script.name)
        stages = directories(run.scratch, tag)
        expected = {path.name: asset_record(path) for directory, names in stages
                    for path in release_files(directory, names)}
        inputs = {"tag": tag, "commit": commit, "assets": expected}
        save_receipt(run.evidence / "release-inputs.json", inputs)
        release = prepare_release(tag, commit, draft=None)
        if release["isDraft"]:
            for directory, names in stages:
                stage(tag, commit, directory, names)
            ensure_release_assets(verified_draft(tag, commit), expected)
            gh("release", "edit", tag, "--draft=false")
        publication = verify_publication(inputs)
        preserve_release_metadata(run, publication)
        try:
            cleanup = run.finish(outcome="published", preview=cleanup_preview)
        except (OSError, ValueError) as exc:
            cleanup = {"run_id": run.directory.name, "state": "deferred",
                       "evidence": str(run.evidence), "errors": [str(exc)]}
    # A previously failed attempt may have been waiting on this publication.
    previous = [entry for entry in recover_publications(root, preview=cleanup_preview)
                if entry["run_id"] != cleanup["run_id"]]
    return {"publication": publication, "cleanup": cleanup, "recovered": previous}


def release_identity(tag, commit):
    return (isinstance(tag, str) and re.fullmatch(r"v\d+\.\d+\.\d+", tag)
            and isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "stage", "publish", "publish-handoff", "recover"])
    parser.add_argument("--platform", choices=["windows", "linux"])
    parser.add_argument("--directory", type=Path, default=Path("dist/release"))
    parser.add_argument("--handoff-directory", type=Path, default=Path("dist/handoff"))
    parser.add_argument("--linux-digest")
    parser.add_argument("--windows-digest")
    parser.add_argument("--cleanup-preview", action="store_true")
    args = parser.parse_args()
    if args.action == "recover":
        print(json.dumps(recover_publications(ROOT, preview=args.cleanup_preview)))
        return
    tag, commit = os.environ["RELEASE_TAG"], os.environ["GITHUB_SHA"]
    if not release_identity(tag, commit):
        raise ValueError("Expected a version tag and full commit")
    version = tag[1:]
    if args.action == "publish-handoff":
        if tag == "v0.10.4" or not (args.linux_digest and args.windows_digest):
            parser.error("publish-handoff requires both digests and a non-baseline release")
        result = publish_handoff(ROOT, tag, commit, args.handoff_directory,
                                 {"linux": args.linux_digest, "windows": args.windows_digest},
                                 cleanup_preview=args.cleanup_preview)
        print(json.dumps(result))
    elif args.action == "prepare":
        prepare_release(tag, commit)
    elif args.action == "stage":
        if not args.platform:
            parser.error("stage requires --platform")
        stage(tag, commit, args.directory, packages(version, args.platform))
    else:
        directory = Path("dist/release-bootstrap")
        directory.mkdir(parents=True, exist_ok=True)
        for path in BOOTSTRAPS:
            shutil.copyfile(path, directory / path.name)
        stage(tag, commit, directory, [p.name for p in BOOTSTRAPS])
        names = packages(version, "windows") + packages(version, "linux") + [p.name for p in BOOTSTRAPS]
        expected = set(names) | {name + ".sha256" for name in names}
        if {a["name"] for a in verified_draft(tag, commit)["assets"]} != expected:
            raise RuntimeError("Unexpected or missing files in the draft release")
        gh("release", "edit", tag, "--draft=false")


if __name__ == "__main__":
    main()

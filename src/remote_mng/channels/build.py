"""Compose releases by adding locked data to a standalone archive. Never load extension code."""
from __future__ import annotations

from contextlib import redirect_stdout
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile

from filelock import FileLock

from ..distribution import MANIFEST, _digest
from ..errors import RemoteError
from ..extensions.contract import decode
from ..install_files import safe_install_path
from ..release_assets import project_skill_archive_name, standalone_archive_name, vscode_extension_name
from ..runtime import platform_tag
from . import companions
from .project import check, local, locked, pretty, profile_from
from .source import authenticate, index_name, installer_record, invalid, key_for, public_key, signed


def _snapshot(root, ref, work, accepted):
    path = local(root, ref)
    stage = work / "input"
    shutil.copyfile(path, stage)
    digest = _digest(stage)
    if digest not in accepted:
        raise RemoteError("distribution_integrity", "A release input changed during the build")
    result = work / digest
    stage.replace(result)
    return result


def _member(name, executable=False):
    info = zipfile.ZipInfo(name)
    info.create_system = 3
    info.external_attr = (stat.S_IFREG | (0o755 if executable else 0o644)) << 16
    info.compress_type = zipfile.ZIP_DEFLATED
    return info


def _compose(core, destination, profile, packages):
    with zipfile.ZipFile(core) as source, zipfile.ZipFile(destination, "x") as output:
        meta = json.loads(source.read(MANIFEST))
        meta.update(version=profile["version"], distribution=profile)
        for row in sorted(source.infolist(), key=lambda row: row.filename):
            if row.filename == MANIFEST:
                continue
            item = _member(row.filename, row.filename == meta["executable"] or row.external_attr >> 16 & 0o111)
            with source.open(row) as inp, output.open(item, "w") as out:
                shutil.copyfileobj(inp, out, length=1024 * 1024)
        for digest, package in sorted(packages.items()):
            name = f"extensions/packages/{digest}.rmgx"
            meta["files"][name] = digest
            output.writestr(_member(name), package.read_bytes())
        output.writestr(_member(MANIFEST), pretty(meta))


def _asset(path):
    digest = _digest(path)
    path.with_name(path.name + ".sha256").write_bytes(f"{digest}  {path.name}\n".encode("ascii"))
    return {"asset": path.name, "bytes": path.stat().st_size, "sha256": digest}


def reviewed_revision(root, expected=None):
    """Both the initial core build and each native installer must match their stated source."""
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root, timeout=10, stderr=subprocess.DEVNULL)

    try:
        revision = git("rev-parse", "HEAD").decode("ascii").strip()
        changes = git("status", "--porcelain=v1", "--untracked-files=all", "--",
                      "scripts", "packaging", "src", "pyproject.toml", "uv.lock", "README.md", "LICENSE")
    except (OSError, subprocess.SubprocessError, ValueError):
        raise invalid("Use the reviewed Git checkout for native builds") from None
    check(expected is None or revision == expected, "Use the same source revision throughout the build")
    check(not changes, "Use a clean checkout for the source, scripts and dependencies")
    return revision


def _installer(directory, work, profile, artifacts):
    # PyInstaller requires its own native, non-frozen Python build environment.
    script = Path(__file__).resolve().parents[3] / "scripts" / "build_offline_installer.py"
    target = platform_tag()
    check(not getattr(sys, "frozen", False) and script.is_file() and target in artifacts,
          "Build a native installer from the matching source checkout and platform archive")
    reviewed_revision(script.parents[1], profile["core"]["revision"])
    spec = importlib.util.spec_from_file_location("rmg_offline_builder", script)
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    params = work / "installer.json"
    asset = artifacts[target]
    params.write_bytes(pretty({"version": profile["version"], "platform": target, "sha256": asset["sha256"],
                               "artifact": str(directory / asset["asset"])}))
    try:
        with redirect_stdout(sys.stderr):
            result = builder.build_installer(params, work / "native", repository="distribution/" + profile["id"],
                                             prerelease=profile["channel"] == "preview")
    except (ValueError, subprocess.SubprocessError) as error:
        raise invalid("The native offline installer could not be built on this host") from error
    dest = directory / result["asset"]
    reviewed_revision(script.parents[1], profile["core"]["revision"])
    shutil.copy2(result["installer"], dest)
    return _asset(dest)


def _generate(root, config, saved, work, stage, key, installer):
    profile = profile_from(saved)
    version = profile["version"]
    packages = {row["sha256"]: _snapshot(root, ref, work, {row["sha256"]})
                for ref, row in zip(config["extensions"], saved["extensions"], strict=True)}
    platforms = {pin["sha256"]: name for name, pin in saved["archives"].items()}
    artifacts = {}
    templates = None
    for ref in config["core"]:
        core = _snapshot(root, ref, work, platforms)
        target = platforms.pop(core.name)
        destination = stage / standalone_archive_name(version, target)
        _compose(core, destination, profile, packages)
        artifacts[target] = _asset(destination)
        if templates is None or target < templates[0]:
            templates = target, core
    skill = stage / project_skill_archive_name(version)
    skill.write_bytes(companions.skill(templates[1], profile, {k: v["sha256"] for k, v in artifacts.items()}))
    data = {**profile, "artifacts": artifacts, "skill": _asset(skill)}
    if "vscode" in config:
        editor = _snapshot(root, config["vscode"], work, {saved["vscode"]["sha256"]})
        vsix = stage / vscode_extension_name(version, distribution=profile["id"])
        vsix.write_bytes(companions.editor(editor, profile))
        data["vscode"] = _asset(vsix)
    release = pretty(signed(data, key))
    (stage / index_name(profile, version)).write_bytes(release)
    (stage / index_name(profile, channel=profile["channel"])).write_bytes(release)
    # The standalone Skill can check its own version even before a runtime exists.
    record = pretty({"version": version, "size": data["skill"]["bytes"], "sha256": data["skill"]["sha256"]})
    (stage / (version + ".json")).write_bytes(record)
    if profile["channel"] == "stable":
        (stage / "latest.json").write_bytes(record)
    if installer:
        native = data["installer"] = _installer(stage, work, profile, artifacts)
        binding = installer_record(profile, release, platform_tag(), native)
        (stage / (native["asset"] + ".json")).write_bytes(pretty(signed(binding, key)))
    for digest_file in [*stage.glob("*.sha256"), stage / (version + ".json"), stage / "latest.json"]:
        if digest_file.exists():
            digest_file.with_name(digest_file.name + ".sig").write_bytes(key.sign(digest_file.read_bytes()))
    return data


def _promote(stage, output, data):
    latest = index_name(data, channel=data["channel"])
    cursors = {"latest.json", "latest.json.sig", latest}
    pending = sorted(stage.iterdir(), key=lambda p: (p.name in cursors, p.name == latest, p.name))
    if (output / latest).exists():
        previous = authenticate(decode((output / latest).read_bytes()), data)
        check(tuple(map(int, data["version"].split("."))) >= tuple(map(int, previous["version"].split("."))),
              "Build older versions in their own directory without replacing the release index")
    for asset in pending:
        destination = output / asset.name
        safe_install_path(destination)
        if destination.exists() and asset.name not in cursors and _digest(destination) != _digest(asset):
            raise RemoteError("distribution_conflict", "The selected version already has different release assets")
    for asset in pending:
        os.replace(asset, output / asset.name)
    result = {**data, "index": str(output / latest)}
    for key in ("skill", "vscode", "installer"):
        if key in result:
            result[key] = {**data[key], "path": str(output / data[key]["asset"])}
    result["artifacts"] = {k: {**v, "path": str(output / v["asset"])} for k, v in data["artifacts"].items()}
    return result


def build(root, home, *, output=None, signing_key=None, installer=False):
    folder = Path(output).absolute() if output else root / "dist"
    safe_install_path(folder)
    check(folder.resolve() != root, "Choose a separate release output directory")
    with FileLock(root / ".distribution.lock", timeout=10):
        config, saved = locked(root)
        key = key_for(home, saved["id"], signing_key)
        check(public_key(key) == saved["publicKey"], "Use the key matching the locked release identity")
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".build-", dir=folder) as temporary:
            work = Path(temporary)
            stage = work / "assets"
            stage.mkdir(mode=0o700)
            data = _generate(root, config, saved, work, stage, key, installer)
            return _promote(stage, folder, data)

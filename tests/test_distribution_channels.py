"""Independent products assembled from verified, immutable upstream payloads."""
import hashlib
import json
from pathlib import Path
import zipfile

import pytest

from remote_mng import __version__
from remote_mng.cli import main
from remote_mng.distribution import MANIFEST
from remote_mng.extensions.packages import build
from remote_mng.extensions.scaffold import init
from remote_mng.runtime import CONTRACTS, platform_tag


def cli(capsys, root, *args, status=0):
    code = main(["--home", str(root / "state"), "--json", "distribution", *map(str, args)])
    result = capsys.readouterr()
    assert code == status, result
    return json.loads(result.out)


def core_archive(root, version=__version__, revision="1" * 40, api=1, platform=None, editor_api=None):
    platform = platform or platform_tag()
    exe = "rmg.exe" if platform.startswith("windows") else "rmg"
    files = {exe: b"test-v1"}
    source = Path(__file__).resolve().parents[1] / "src/remote_mng/assets/claude_skill/remote-mng"
    for path in source.rglob("*"):
        if path.is_file():
            files["_internal/remote_mng/assets/claude_skill/remote-mng/" + path.relative_to(source).as_posix()] = path.read_bytes()
    meta = {"format": 1, "product": "remote-mng", "version": version, "contracts": CONTRACTS,
            "platform": platform, "executable": exe, "extension_api": api, "revision": revision,
            "files": {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}}
    if editor_api is not None:
        meta["vscode_api"] = editor_api
    archive = root / f"core-{platform}-{revision[:7]}.zip"
    with zipfile.ZipFile(archive, "w") as out:
        out.writestr(MANIFEST, json.dumps(meta))
        for key, data in files.items():
            out.writestr(key, data)
    return archive


def prepare(capsys, root, source="offline"):
    channel = root / "lab-tools"
    cli(capsys, root, "init", channel, "--source", source)
    init(root / "notes", "declarative")
    addon = build(root / "notes")
    core = core_archive(root)
    receipt = cli(capsys, root, "sync", channel, "--core", core, "--extension", addon["path"])
    return channel, addon, core, receipt


def test_build_from_locked_inputs_and_reject_changed_package(tmp_path, capsys):
    project, addon, core, receipt = prepare(capsys, tmp_path)
    assert receipt["core"]["version"] == __version__ and receipt["version"] == "1.0.0"
    assert receipt["core"]["revision"] == "1" * 40
    assert receipt["extensions"][0]["sha256"] == addon["sha256"]
    lock = project / "distribution.lock"
    assert str(tmp_path) not in lock.read_text()
    original = core.read_bytes()
    result = cli(capsys, tmp_path, "build", project)
    assert core.read_bytes() == original
    platform = platform_tag()
    payload = result["artifacts"][platform]
    archive = Path(payload["path"])
    assert archive.is_file()
    with zipfile.ZipFile(archive) as data:
        meta = json.loads(data.read(MANIFEST))
        assert meta["version"] == "1.0.0"
        assert meta["distribution"]["core"]["version"] == __version__
        assert meta["distribution"]["id"] == "lab-tools"
        assert meta["distribution"]["source"] == "offline"
        assert data.read(meta["executable"]) == b"test-v1"
        for name, digest in meta["files"].items():
            assert hashlib.sha256(data.read(name)).hexdigest() == digest
    with zipfile.ZipFile(result["skill"]["path"]) as skill:
        assert "remote-mng-lab-tools/SKILL.md" in skill.namelist()
        assert not any(b"LX-Cel/remote-mng" in skill.read(item) for item in skill.namelist())
    assert cli(capsys, tmp_path, "build", project)["artifacts"] == result["artifacts"]
    Path(addon["path"]).write_bytes(b"interrupted")
    error = cli(capsys, tmp_path, "build", project, status=1)
    assert error["error"]["code"] == "distribution_integrity"
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == payload["sha256"]


def test_sync_requires_compatible_core_and_keeps_both_repositories_unchanged(tmp_path, capsys):
    project, addon, core, _ = prepare(capsys, tmp_path)
    before = {p: p.read_bytes() for p in project.glob("distribution.*")}
    broken = core_archive(tmp_path, "1.0.0", "2" * 40, api=2)
    problem = cli(capsys, tmp_path, "sync", project, "--core", broken, "--version", "1.0.1", status=1)
    assert problem["error"]["code"] == "extension_incompatible"
    assert all(p.read_bytes() == data for p, data in before.items())
    updated = core_archive(tmp_path, "0.51.0", "3" * 40)
    receipt = cli(capsys, tmp_path, "sync", project, "--core", updated, "--version", "1.0.1")
    assert receipt["core"]["revision"] == "3" * 40
    assert receipt["extensions"][0]["sha256"] == addon["sha256"]
    assert core.exists()


def test_verify_update_sources_and_reject_substitution(capsys, tmp_path):
    from remote_mng.channels.source import download, release_for
    from remote_mng.errors import RemoteError
    channel, _, _, _ = prepare(capsys, tmp_path, (tmp_path / "lab-tools/dist").as_uri())
    result = cli(capsys, tmp_path, "build", channel)
    selection = release_for(result, platform_tag())
    assert selection == release_for(result, platform_tag(), "v1.0.0")
    archive = tmp_path / "download.zip"
    download(result, selection, archive)
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == selection["sha256"]
    Path(result["artifacts"][platform_tag()]["path"]).write_bytes(b"wrong zip")
    with pytest.raises(RemoteError, match="Download"):
        download(result, selection, tmp_path / "unexpected.zip")
    assert not (tmp_path / "unexpected.zip").exists()

    index = Path(result["index"])
    metadata = json.loads(index.read_bytes())
    metadata["release"]["version"] = "1.0.1"
    index.write_text(json.dumps(metadata))
    with pytest.raises(RemoteError, match="signature"):
        release_for(result, platform_tag())


def test_source_limits_and_reserved_id(capsys, tmp_path):
    from remote_mng.channels.source import source_type
    from remote_mng.errors import RemoteError
    for value in ("http://example.test", "https://host/?q=x", "https://host/path#fragment",
                  "file://server/share", "/local/path", "https://reader@host", "github:unbound"):
        with pytest.raises(RemoteError):
            source_type(value)
    assert source_type("https://example.test/path") == "static"
    assert source_type("github:example/tools") == "github"
    result = cli(capsys, tmp_path, "init", tmp_path / "remote-mng", status=1)
    assert result["error"]["code"] == "invalid_distribution"
    assert not (tmp_path / "remote-mng/distribution.yaml").exists()


def test_side_by_side_installation_does_not_override_shared_commands(tmp_path, capsys):
    import os
    import subprocess
    import sys
    project, *_ = prepare(capsys, tmp_path)
    result = cli(capsys, tmp_path, "build", project)
    folder = tmp_path / "owned"
    folder.mkdir()
    binary = folder / ("rmg.exe" if os.name == "nt" else "rmg")
    with zipfile.ZipFile(result["artifacts"][platform_tag()]["path"]) as data:
        data.extract(MANIFEST, folder)
    profile = tmp_path / "profile"
    profile.mkdir()
    prior = "# >>> remote-mng command >>>\nexport PATH=personal\n# <<< remote-mng command <<<\n"
    (profile / ".bashrc").write_text(prior)
    app = tmp_path / "app"
    app.mkdir()
    (app / ".remote-mng-install.json").write_text(json.dumps({"home": str(tmp_path / "state")}))
    env = dict(os.environ, HOME=str(profile), USERPROFILE=str(profile), XDG_CONFIG_HOME=str(profile / ".config"),
               ZDOTDIR=str(profile), RMG_HOME=str(tmp_path / "original-home"))
    body = """import json,sys
sys.frozen=True
sys.executable=sys.argv[1]
from remote_mng.command_install import install_command
from remote_mng.runtime import management_home
from remote_mng.skill_install import SKILL_NAME
print(json.dumps([install_command(sys.argv[2]), str(management_home()), SKILL_NAME]))
"""
    output = subprocess.check_output([sys.executable, "-I", "-c", body, str(binary), str(app)], env=env)
    state, home, name = json.loads(output)
    assert state["command"] == "rmg-lab-tools ui"
    assert name == "remote-mng-lab-tools" and Path(home) == profile / ".remote-mng-lab-tools"
    commands = {p.stem for p in (app / "commands").iterdir()}
    assert commands == {"rmg-lab-tools", "remote-mng-lab-tools"}
    assert (profile / ".bashrc").read_text().startswith(prior)
    if os.name != "nt":
        assert state["state"] == "ready"
        assert "remote-mng-lab-tools command" in (profile / ".bashrc").read_text()


def test_homes_for_different_signers_cannot_be_reused(capsys, tmp_path):
    from remote_mng.errors import RemoteError
    from remote_mng.identity import check_home, stamp
    project, _, _, first = prepare(capsys, tmp_path)
    home = tmp_path / "selected"
    home.mkdir()
    check_home(home, first, claim=True)
    assert stamp(first) == stamp({**first, "version": "2.0.1"})
    check_home(home, {**first, "version": "2.0.1"})
    for other in (None, {**first, "id": "another"}, {**first, "source": "github:example/tools"},
                  {**first, "publicKey": "unknown"}):
        with pytest.raises(RemoteError, match="state directory"):
            check_home(home, other)
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "config.json").write_text("{}")
    with pytest.raises(RemoteError, match="state directory"):
        check_home(legacy, first, claim=True)
    assert len(list(legacy.iterdir())) == 1
    assert cli(capsys, tmp_path, "verify", project) == first


def test_standalone_skill_verifies_release_before_a_runtime_exists(capsys, tmp_path):
    import subprocess
    from test_skill_install import bash_executable, isolated_shell_system
    project, *_ = prepare(capsys, tmp_path, (tmp_path / "lab-tools/dist").as_uri())
    built = cli(capsys, tmp_path, "build", project)
    with zipfile.ZipFile(built["skill"]["path"]) as package:
        package.extractall(tmp_path / "skills")
    script = tmp_path / "skills/remote-mng-lab-tools/scripts/skill-release.sh"
    env = isolated_shell_system(tmp_path)
    env["RMG_SKILL_MIRROR"] = "https://unused.invalid"
    command = [bash_executable(), "--noprofile", "--norc", script.as_posix(), "check", "latest"]
    result = subprocess.run(command, env=env, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    assert result.stdout.decode().split() == ["1.0.0", built["skill"]["sha256"], str(built["skill"]["bytes"])]
    published = project / "dist/latest.json"
    published.write_bytes(published.read_bytes().replace(b"1.0.0", b"1.1.0"))
    result = subprocess.run(command, env=env, capture_output=True, timeout=20)
    assert result.returncode == 2 and not result.stdout
    assert "签名" in result.stderr.decode("utf-8", "replace")


def test_incremental_sync_keeps_other_pins_and_requires_explicit_removal(tmp_path, capsys):
    project, first, _, original = prepare(capsys, tmp_path)
    folder = tmp_path / "sample"
    init(folder, "declarative")
    second = build(folder)
    updated = cli(capsys, tmp_path, "sync", project, "--version", "1.0.1", "--extension", second["path"])
    assert updated["archives"] == original["archives"]
    assert [x["sha256"] for x in updated["extensions"]] == [first["sha256"], second["sha256"]]
    manifest = folder / "extension.yaml"
    manifest.write_text(manifest.read_text().replace("1.0.0", "1.1.0"))
    next_pkg = build(folder)
    updated = cli(capsys, tmp_path, "sync", project, "--version", "1.1.0", "--extension", next_pkg["path"])
    assert updated["extensions"][0] == original["extensions"][0]
    assert updated["extensions"][1]["sha256"] == next_pkg["sha256"]
    removed = cli(capsys, tmp_path, "sync", project, "--version", "1.2.0", "--remove-extension", "sample")
    assert removed["extensions"] == original["extensions"]


def test_invalid_lock_cannot_replace_reviewed_assets(tmp_path, capsys):
    project, *_ = prepare(capsys, tmp_path)
    lock = project / "distribution.lock"
    lock.write_text("[]")
    result = cli(capsys, tmp_path, "verify", project, status=1)
    assert result["error"]["code"] == "distribution_integrity"
    assert not (project / "dist").exists()


@pytest.mark.asyncio
async def test_first_preparation_records_owner_before_running_the_candidate(tmp_path, monkeypatch):
    from remote_mng import distribution as dist
    from remote_mng.errors import RemoteError

    # A checksum failure leaves an empty, owned root which can be reused only by this publisher.
    root = tmp_path / "new"
    archive = tmp_path / "candidate.zip"
    archive.write_bytes(b"incomplete")
    monkeypatch.setattr(dist, "DISTRIBUTION_STAMP", "2" * 64)
    for _ in range(2):
        with pytest.raises(RemoteError) as error:
            await dist.prepare_artifact(archive, "f" * 64, install_dir=root)
        assert error.value.code == "artifact_checksum_mismatch"
        assert dist.installation_status(root)["installed"] is False
    for other in ("", "3" * 64):
        monkeypatch.setattr(dist, "DISTRIBUTION_STAMP", other)
        with pytest.raises(RemoteError) as error:
            await dist.prepare_artifact(archive, "f" * 64, install_dir=root)
        assert error.value.code == "distribution_mismatch"


def test_release_identity_requires_consistent_core_inventory_and_grants(tmp_path, capsys):
    from copy import deepcopy
    from remote_mng.identity import profile_of
    from remote_mng.errors import RemoteError

    root, *_ = prepare(capsys, tmp_path)
    build_info = cli(capsys, tmp_path, "build", root)
    with zipfile.ZipFile(build_info["artifacts"][platform_tag()]["path"]) as archive:
        manifest = json.loads(archive.read(MANIFEST))
    assert profile_of(manifest)["id"] == root.name
    for change in (
        {"format": True}, {"apiVersion": True}, {"name": None}, {"name": "\t"},
        {"id": "con"}, {"publicKey": "bad-key"}, {"source": "ftp://example.invalid"},
        {"channel": "unknown"}, {"extensions": [None]}, {"extensions": manifest["distribution"]["extensions"] * 2},
    ):
        data = deepcopy(manifest)
        data["distribution"].update(change)
        with pytest.raises(RemoteError, match="identity"):
            profile_of(data)
    for change in ({"id": "bad.id"}, {"sha256": "a" * 64}, {"permissions": ["target.write"]}, {"version": True}):
        data = deepcopy(manifest)
        data["distribution"]["extensions"][0].update(change)
        with pytest.raises(RemoteError, match="identity"):
            profile_of(data)
    for change in ({"revision": "f" * 40}, {"extension_api": 77}, {"distribution": None}):
        with pytest.raises(RemoteError, match="identity"):
            profile_of({**manifest, **change})
    with pytest.raises(RemoteError, match="identity"):
        profile_of({k: v for k, v in manifest.items() if k != "distribution"})


def test_first_local_extension_claims_an_independent_state_before_writing(tmp_path, capsys, monkeypatch):
    from remote_mng import runtime
    from remote_mng.errors import RemoteError
    from remote_mng.identity import check_home

    _, package, _, info = prepare(capsys, tmp_path)
    monkeypatch.setattr(runtime, "DISTRIBUTION", info)
    home = tmp_path / "dedicated"
    assert main(["--json", "--home", str(home), "extension", "install", package["path"],
                 "--sha256", package["sha256"]]) == 0
    capsys.readouterr()
    check_home(home, info)
    with pytest.raises(RemoteError):
        check_home(home, None)


def test_offline_skill_describes_only_its_supported_source(tmp_path, capsys):
    project, *_ = prepare(capsys, tmp_path)
    info = cli(capsys, tmp_path, "build", project)
    with zipfile.ZipFile(info["skill"]["path"]) as package:
        def read(name):
            return package.read("remote-mng-lab-tools/" + name).decode()

        guide = read("SKILL.md")
        assert "--prepare --offline" in guide and "下载本机平台" not in guide
        assert "bash \"$entry\" check\n" not in read("references/skill-updates.md")
        assert "GitHub CLI" not in read("references/updates.md")


def test_launcher_can_prepare_a_pinned_version_beside_another_install(tmp_path, capsys):
    import subprocess
    from test_skill_install import bash_executable, isolated_shell_system
    from remote_mng.identity import stamp

    project, _, _, pin = prepare(capsys, tmp_path)
    built = cli(capsys, tmp_path, "build", project)
    with zipfile.ZipFile(built["skill"]["path"]) as package:
        package.extractall(tmp_path / "skills")
    entry = tmp_path / "skills/remote-mng-lab-tools/scripts/rmg.sh"
    profile = tmp_path / "profile"
    env = isolated_shell_system(profile)
    def shell_path(path):
        data = path.as_posix()
        return "/" + data[0].lower() + data[2:] if data[1:3] == ":/" else data

    env["LOCALAPPDATA"] = env["HOME"] = shell_path(profile)
    env["RMG_SKILL_HOME"] = shell_path(tmp_path / "cache")
    for directory in (profile / ".local/share", profile):
        path = directory / "remote-mng-lab-tools/bin/rmg"
        path.parent.mkdir(parents=True)
        path.write_bytes(("#!/bin/sh\nif [ \"$1\" = --version ]; then echo 'remote-mng 1.0.2'; "
                          f"else echo '\"{stamp(pin)}\"'; fi\n").encode())
        path.chmod(0o700)
    cmd = [bash_executable(), "--noprofile", "--norc", entry.as_posix(), "--version"]
    proc = subprocess.run(cmd, env=env, capture_output=True, timeout=20)
    assert proc.returncode == 2 and b"RMG_SKILL_NEEDS_CLI" in proc.stderr
    env["RMG_CLI"] = shell_path(path)
    proc = subprocess.run(cmd, env=env, capture_output=True, timeout=20)
    assert proc.returncode == 2 and b"RMG_SKILL_NEEDS_CLI" not in proc.stderr


def test_publish_gate_checks_exact_locked_assets_without_a_private_key(capsys, tmp_path):
    project, *_ = prepare(capsys, tmp_path)
    release = cli(capsys, tmp_path, "build", project)
    folder = project / "dist"
    args = ["verify", project, "--artifacts", folder]
    (tmp_path / "state/signing/lab-tools.key").rename(tmp_path / "saved.key")
    info = cli(capsys, tmp_path, *args)
    assert info["state"] == "verified" and info["installers"] == []
    assert set(info["assets"]) == {release["skill"]["asset"], release["artifacts"][platform_tag()]["asset"]}
    assert cli(capsys, tmp_path, *args, "--require-installers", status=1)["error"]["code"] == "distribution_integrity"
    for name in (release["skill"]["asset"], release["skill"]["asset"] + ".sha256.sig", "latest.json",
                 "1.0.0.json.sig", Path(release["index"]).name, release["artifacts"][platform_tag()]["asset"]):
        path = folder / name
        original = path.read_bytes()
        path.write_bytes(original + b"x")
        error = cli(capsys, tmp_path, *args, status=1)["error"]
        assert error["code"] == "distribution_integrity"
        path.write_bytes(original)


def test_publish_gate_requires_signed_native_installers_for_all_platforms(tmp_path, capsys, monkeypatch):
    from remote_mng.channels import build as builder
    from remote_mng.release_assets import offline_installer_name

    project, *_ = prepare(capsys, tmp_path)
    folder = project / "dist"

    def make_native(directory, work, profile, artifacts):
        path = directory / offline_installer_name(profile["version"], platform_tag())
        path.write_bytes(b"stand-in for the native build process")
        return builder._asset(path)

    monkeypatch.setattr(builder, "_installer", make_native)
    result = cli(capsys, tmp_path, "build", project, "--installer")
    setup = Path(result["installer"]["path"])
    args = ["verify", project, "--artifacts", folder, "--require-installers"]
    verified = cli(capsys, tmp_path, *args)
    assert verified["installers"] == [platform_tag()]
    assert verified["assets"][setup.name]["sha256"] == result["installer"]["sha256"]
    setup.write_bytes(b"replaced installer")
    (folder / (setup.name + ".sha256")).write_text(hashlib.sha256(setup.read_bytes()).hexdigest() + "  " + setup.name + "\n")
    assert cli(capsys, tmp_path, *args, status=1)["error"]["code"] == "distribution_integrity"


@pytest.mark.parametrize("marker", [".rmg-ready", "extensions/packages", "installed"])
def test_missing_release_manifest_never_switches_a_managed_binary_to_default(tmp_path, monkeypatch, marker):
    import sys

    from remote_mng.errors import RemoteError
    from remote_mng.identity import selected

    root = tmp_path / "app"
    folder = root / "versions/1.2.3" if marker == "installed" else root
    folder.mkdir(parents=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(folder / "rmg"))
    if marker == "installed":
        (root / ".remote-mng-install.json").write_text('{"distribution_stamp":"other"}')
    elif marker == ".rmg-ready":
        (folder / marker).touch()
    else:
        (folder / marker).mkdir(parents=True)
    with pytest.raises(RemoteError, match="release") as exc:
        selected()
    assert exc.value.code == "invalid_distribution"


def test_release_inventory_cannot_silently_drop_distribution_identity(tmp_path, monkeypatch):
    import sys

    from remote_mng.errors import RemoteError
    from remote_mng.identity import selected

    image = tmp_path / "versions/1.2.3"
    image.mkdir(parents=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(image / "rmg.exe"))
    (image / MANIFEST).write_text('{"version":"1.2.3","files":{}}')
    (tmp_path / ".remote-mng-install.json").write_text('{"distribution_stamp":"other"}')
    with pytest.raises(RemoteError) as exc:
        selected()
    assert exc.value.code == "invalid_distribution"


@pytest.mark.parametrize(("uri", "expected"), [
    ("file:///D:/team%20tools/feed", "D:/team tools/feed"),
    ("file:///srv/team%20tools/feed", "/srv/team tools/feed"),
])
def test_skill_directory_source_is_independent_of_the_build_machine(tmp_path, capsys, uri, expected):
    project, *_ = prepare(capsys, tmp_path, uri)
    info = cli(capsys, tmp_path, "build", project)
    with zipfile.ZipFile(info["skill"]["path"]) as package:
        for script in ("prepare", "skill-release"):
            contents = package.read("remote-mng-lab-tools/scripts/" + script + ".sh").decode()
            assert f"cat -- '{expected}'/" in contents


@pytest.mark.parametrize("uri", ["file:////host/path", "file:///%5C%5Chost", "file:///dir%00", "file:///dir%0A"])
def test_invalid_directory_source_rejected_before_creating_files(tmp_path, capsys, uri):
    result = cli(capsys, tmp_path, "init", tmp_path / "sample", "--source", uri, status=1)
    assert result["error"]["code"] == "invalid_distribution"
    assert not (tmp_path / "sample").exists()


def test_two_builds_with_the_same_release_identity_are_not_interchangeable(tmp_path, capsys, monkeypatch):
    from remote_mng.channels import build as builder
    from remote_mng.release_assets import offline_installer_name

    def native(folder, work, profile, artifacts):
        path = folder / offline_installer_name(profile["version"], platform_tag())
        path.write_text(artifacts[platform_tag()]["sha256"])
        return builder._asset(path)

    monkeypatch.setattr(builder, "_installer", native)
    project, _, core, _ = prepare(capsys, tmp_path)
    one = tmp_path / "first"
    first = cli(capsys, tmp_path, "build", project, "--out", one, "--installer")
    assert cli(capsys, tmp_path, "verify", project, "--artifacts", one,
               "--require-installers")["state"] == "verified"
    # Another build of the same revision. Even a change in the upstream ZIP alone matters.
    with zipfile.ZipFile(core, "a") as archive:
        archive.comment = b"second build"
    second_project = tmp_path / "second"
    second_project.mkdir()
    (second_project / "distribution.yaml").write_bytes((project / "distribution.yaml").read_bytes())
    cli(capsys, tmp_path, "lock", second_project)
    two = tmp_path / "new"
    second = cli(capsys, tmp_path, "build", second_project, "--out", two, "--installer")
    assert first["version"] == second["version"] and first["core"] == second["core"]

    def verify(root, folder, status):
        return cli(capsys, tmp_path, "verify", root, "--artifacts", folder, "--require-installers", status=status)

    assert verify(second_project, two, 0)["state"] == "verified"
    assert verify(second_project, one, 1)["error"]["code"] == "distribution_integrity"
    for asset in one.glob(first["installer"]["asset"] + "*"):
        (two / asset.name).write_bytes(asset.read_bytes())
    assert verify(second_project, two, 1)["error"]["code"] == "distribution_integrity"


def test_native_build_rejects_dirty_source_before_loading_build_scripts(tmp_path, monkeypatch, capsys):
    import subprocess
    from remote_mng.channels import build as builder

    repo = tmp_path / "upstream"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    script = scripts / "build_offline_installer.py"
    script.write_text("# original\n")

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo).decode().strip()

    git("init", "-q")
    git("add", "scripts")
    git("-c", "user.name=Example", "-c", "user.email=example@example.invalid",
        "commit", "-q", "-m", "Reviewed source")
    project = tmp_path / "sample"
    cli(capsys, tmp_path, "init", project)
    cli(capsys, tmp_path, "sync", project, "--core", core_archive(tmp_path, revision=git("rev-parse", "HEAD")))
    from remote_mng.errors import RemoteError
    assert builder.reviewed_revision(repo) == git("rev-parse", "HEAD")
    script.write_text("raise ValueError('unreviewed script was loaded')\n")
    with pytest.raises(RemoteError, match="clean"):
        builder.reviewed_revision(repo)
    monkeypatch.setattr(builder, "__file__", str(repo / "src/remote_mng/channels/build.py"))
    error = cli(capsys, tmp_path, "build", project, "--installer", status=1)["error"]
    assert error["code"] == "invalid_distribution"
    assert "clean" in error["message"]


def test_first_release_version_does_not_disable_core_bootstrap(tmp_path, capsys):
    from test_offline_setup import builder
    project = tmp_path / "new-tools"
    cli(capsys, tmp_path, "init", project)
    cli(capsys, tmp_path, "sync", project, "--core", core_archive(tmp_path), "--version", "0.1.0")
    result = cli(capsys, tmp_path, "build", project)
    archive = result["artifacts"][platform_tag()]
    plan = tmp_path / "build.json"
    plan.write_text(json.dumps({"version": "0.1.0", "artifact": archive["path"],
                                "platform": platform_tag(), "sha256": archive["sha256"]}))
    _, meta, _ = builder.prepare(plan, tmp_path / "output", "distribution/new-tools", False)
    assert meta["version"] == "0.1.0"


@pytest.mark.parametrize(("script", "marker"), [
    ("rmg", "runtimes/$platform"), ("rmg", "state/$platform"), ("rmg", "unset PYTHONPATH"),
    ("skill-update", ".remote-mng-project.lock"), ("skill-files", "remote-mng/"),
    ("skill-files", "$entry.FullName.Substring($prefix.Length)"), ("skill-files", "$prefix = 'remote-mng/'"),
    ("skill-files", "$entry.FullName.StartsWith($prefix, [StringComparison]::Ordinal)"),
    ("skill-release", '"$stage/payload" "$stage/records"'),
])
def test_template_drift_refuses_unbound_companions(script, marker):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from remote_mng.channels.skill_templates import personalize
    from remote_mng.channels.source import public_key
    from remote_mng.errors import RemoteError
    from remote_mng.skill_install import _source_files

    files = _source_files()
    path = f"scripts/{script}.sh"
    assert marker.encode() in files[path]
    files[path] = files[path].replace(marker.encode(), b"new structure")
    profile = {"id": "sample", "version": "1.2.3", "source": "https://example.invalid",
               "publicKey": public_key(Ed25519PrivateKey.generate())}
    with pytest.raises(RemoteError) as issue:
        personalize(files, profile)
    assert issue.value.code == "invalid_distribution"


def test_personalize_handles_previous_skill_archive_layout():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from remote_mng.channels.skill_templates import personalize
    from remote_mng.channels.source import public_key
    from remote_mng.skill_install import _source_files

    profile = {"id": "sample-tools", "version": "1.2.3", "source": "offline",
               "publicKey": public_key(Ed25519PrivateKey.generate())}
    key = "scripts/skill-files.sh"
    current = _source_files()
    legacy = current.copy()
    legacy[key] = (current[key].replace(b"\r\n", b"\n").replace(b"        $prefix = 'remote-mng/'\n", b"")
                   .replace(b"StartsWith($prefix,", b"StartsWith('remote-mng/',")
                   .replace(b"Substring($prefix.Length)", b"Substring(11)"))
    assert b"Substring(11)" in legacy[key]
    personalize(current, profile)
    personalize(legacy, profile)
    assert b"$prefix = 'remote-mng-sample-tools/'" in current[key]
    assert current[key] == legacy[key]


def test_sync_refuses_a_65th_extension_without_breaking_the_reviewed_set(tmp_path, capsys):
    project, _, _, _ = prepare(capsys, tmp_path)
    inputs = []
    for index in range(64):
        folder = tmp_path / f"sample-{index}"
        init(folder, "declarative")
        inputs.extend(["--extension", build(folder)["path"]])
    cli(capsys, tmp_path, "sync", project, "--version", "1.1.0", *inputs[:-2])
    files = [project / "distribution.yaml", project / "distribution.lock"]
    prior = [f.read_bytes() for f in files]
    problem = cli(capsys, tmp_path, "sync", project, "--version", "1.2.0", *inputs[-2:], status=1)
    assert problem["error"]["code"] == "invalid_distribution"
    assert [f.read_bytes() for f in files] == prior
    cli(capsys, tmp_path, "verify", project)
    changed = cli(capsys, tmp_path, "sync", project, "--version", "1.2.0",
                  "--remove-extension", "notes", *inputs[-2:])
    assert len(changed["extensions"]) == 64
    assert changed["extensions"][-1]["id"] == "sample-63"


def editor_file(root, *, marker=None, exclude=None):
    package = root / "upstream.vsix"
    editor = Path(__file__).resolve().parents[1] / "extensions/vscode"
    with zipfile.ZipFile(package, "w") as out:
        out.writestr("extension/package.json", (editor / "package.json").read_bytes())
        out.writestr("extension.vsixmanifest",
                     f'<PackageManifest xmlns="urn:test"><Metadata><Identity Id="remote-mng" Publisher="remote-mng" '
                     f'Version="{__version__}"/><DisplayName>remote-mng</DisplayName></Metadata></PackageManifest>')
        for module in ("extension", "release", "contributions", "runtime"):
            if module != exclude:
                out.writestr(f"extension/dist/{module}.js", 'require("./release");')
        if marker is not None:
            out.writestr("extension/dist/rmg-build.json", json.dumps(marker))
    return package


@pytest.mark.parametrize(("core_api", "marker", "missing"), [
    (None, None, "release"), (1, None, None), (2, {"apiVersion": 1, "revision": "1" * 40}, None),
    (1, {"apiVersion": 2, "revision": "1" * 40}, None),
    (1, {"apiVersion": True, "revision": "1" * 40}, None),
    (1, {"apiVersion": 1, "revision": "2" * 40}, None),
    (1, {"apiVersion": 1, "revision": "1" * 40}, "runtime"),
    (1, {"apiVersion": 1, "revision": "1" * 40}, "extension"),
])
def test_reject_mismatched_editor_before_pinning(tmp_path, capsys, core_api, marker, missing):
    project = tmp_path / "lab-tools"
    cli(capsys, tmp_path, "init", project)
    original = (project / "distribution.yaml").read_bytes()
    result = cli(capsys, tmp_path, "sync", project, "--core", core_archive(tmp_path, editor_api=core_api),
                 "--vscode", editor_file(tmp_path, marker=marker, exclude=missing), status=1)
    assert result["error"]["code"] == "distribution_incompatible"
    assert (project / "distribution.yaml").read_bytes() == original
    assert not (project / "distribution.lock").exists()


@pytest.mark.parametrize("api", [None, 1])
def test_compatible_editor_keeps_original_entry_point_and_isolated_namespace(tmp_path, capsys, api):
    project = tmp_path / "lab-tools"
    cli(capsys, tmp_path, "init", project)
    marker = {"apiVersion": 1, "revision": "1" * 40} if api else None
    source = editor_file(tmp_path, marker=marker)
    cli(capsys, tmp_path, "sync", project, "--core", core_archive(tmp_path, editor_api=api), "--vscode", source)
    built = cli(capsys, tmp_path, "build", project)
    with zipfile.ZipFile(built["vscode"]["path"]) as result, zipfile.ZipFile(source) as old:
        manifest = json.loads(result.read("extension/package.json"))
        assert manifest["rmgRelease"]["namespace"] == "remoteMng_lab_tools"
        assert manifest["name"] == "remote-mng-lab-tools"
        for key in old.namelist():
            if key.startswith("extension/dist/"):
                assert old.read(key) == result.read(key)


@pytest.mark.parametrize("empty", [None, "", "  ", False, []])
def test_lock_rejects_empty_editor_references_before_publishing(tmp_path, capsys, empty):
    project, *_ = prepare(capsys, tmp_path)
    config, lock = project / "distribution.yaml", project / "distribution.lock"
    before = lock.read_bytes()
    settings = json.loads(config.read_bytes())
    settings.update(version="1.0.1", vscode=empty)
    config.write_text(json.dumps(settings), encoding="utf-8")
    assert cli(capsys, tmp_path, "lock", project, status=1)["error"]["code"] == "invalid_distribution"
    assert lock.read_bytes() == before
    del settings["vscode"]
    config.write_text(json.dumps(settings), encoding="utf-8")
    assert "vscode" not in cli(capsys, tmp_path, "lock", project)


def test_editor_stamping_includes_shared_assets_and_package_files(tmp_path):
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required by the editor build")
    editor = tmp_path / "extensions/vscode"
    source = Path(__file__).resolve().parents[1] / "extensions/vscode"
    shutil.copytree(source / "scripts", editor / "scripts")
    (editor / "dist").mkdir()
    dashboard = tmp_path / "src/remote_mng/assets/dashboard"
    dashboard.mkdir(parents=True)
    inputs = [dashboard / name for name in ("terminal-text.js", "xterm.js", "xterm-fit.js", "xterm.css", "xterm-LICENSE")]
    inputs += [editor / "README.md", editor / "LICENSE"]
    for file in inputs:
        file.write_bytes(b"reviewed")

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path).decode().strip()

    git("init", "-q")
    git("add", ".")
    git("-c", "user.name=Example", "-c", "user.email=example@example.invalid",
        "commit", "-q", "--no-gpg-sign", "-m", "Reviewed sources")

    def stamp():
        return subprocess.run([node, "scripts/revision.cjs"], cwd=editor, capture_output=True, timeout=15)

    assert stamp().returncode == 0
    marker = editor / "dist/rmg-build.json"
    assert json.loads(marker.read_bytes())["revision"] == git("rev-parse", "HEAD")
    for file in inputs:
        file.write_bytes(b"edited")
        assert stamp().returncode != 0, file.name
        file.write_bytes(b"reviewed")
    assert stamp().returncode == 0

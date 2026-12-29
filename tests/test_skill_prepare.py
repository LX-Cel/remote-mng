"""The Skill preparation stage uses only isolated, synthetic release packages."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import zipfile

import pytest

from test_skill_install import bash_executable, isolated_shell_system


SCRIPT = (Path(__file__).parents[1] / "src/remote_mng/assets/claude_skill/remote-mng/scripts/prepare.sh")
VERSION = "0.33.0"
PLATFORM = "windows-x86_64" if os.name == "nt" else "linux-x86_64"
EXE = "rmg.exe" if os.name == "nt" else "rmg"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def artifact(tmp_path, *, reported=VERSION, version=VERSION, platform=PLATFORM, extra=None, modified=False):
    executable = ("#!/bin/sh\nset -eu\n[ \"$#\" = 1 ] && [ \"$1\" = --version ] || exit 1\n"
                  f"echo checked >> \"$RMG_PREPARE_PROBE\"\nprintf 'remote-mng {reported}\\r\\n'\n").encode()
    files = {EXE: executable, "_internal/runtime.txt": b"module"}
    if extra:
        files[extra[0]] = b"fake"
    manifest = {"format": 1, "product": "remote-mng", "platform": platform, "version": version,
                "executable": EXE, "files": {k: digest(v) for k, v in files.items()}}
    archive = tmp_path / "member's 离线包.zip"
    if modified:
        files["_internal/runtime.txt"] = b"damaged"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as output:
        for name, data in files.items():
            entry = zipfile.ZipInfo(name)
            entry.external_attr = (extra[1] if extra and extra[0] == name else stat.S_IFREG | 0o755) << 16
            output.writestr(entry, data)
        output.writestr("rmg-release.json", json.dumps(manifest))
    return archive, digest(archive.read_bytes())


@pytest.fixture
def isolated(tmp_path):
    cache = tmp_path / "member's 中文 cache" / VERSION
    home = tmp_path / "empty"
    home.mkdir()
    probe = tmp_path / "called"
    bash = bash_executable()

    def invoke(archive, sha, *, script=SCRIPT, target=cache, download=None):
        env = dict(isolated_shell_system(home), RMG_PREPARE_PROBE=probe.as_posix(), RMG_SKILL_DOWNLOAD="no-network")
        args = ["--offline", archive.as_posix(), sha]
        if download:
            env.update(RMG_SKILL_DOWNLOAD=download, STUB_ZIP=archive.as_posix(), STUB_HASH=sha,
                       STUB_TOOL=(tmp_path / "download.sh").as_posix(), STUB_ASSET=f"remote-mng-{VERSION}-{PLATFORM}.zip")
            args = []
        return subprocess.run([bash, "--noprofile", "--norc", script.as_posix(), VERSION, target.as_posix(),
                               *args], env=env, cwd=home, input="",
                              text=True, encoding="utf-8", capture_output=True, timeout=120 if os.name == "nt" else 30)

    yield invoke, cache, probe
    assert not any((home / name).exists() for name in ("state", "installation", "claude"))
    assert not list(tmp_path.rglob(".rmg-prepare.*"))


def test_prepare_verified_isolated_cli_once(isolated, tmp_path):
    invoke, cache, probe = isolated
    archive, sha = artifact(tmp_path)
    result = invoke(archive, sha.upper())
    assert result.returncode == 0, result.stderr
    assert probe.read_text().splitlines() == ["checked"]
    assert (cache / ".rmg-ready").read_text().strip() == digest((cache / EXE).read_bytes())
    assert (cache / "_internal/runtime.txt").read_bytes() == b"module"
    assert invoke(archive, sha).returncode != 0
    assert probe.read_text().splitlines() == ["checked"]


@pytest.mark.parametrize("problem", ["digest", "zip", "file", "reported", "version", "platform"])
def test_prepare_no_publication_before_all_checks(isolated, tmp_path, problem):
    invoke, cache, probe = isolated
    kwargs = {"file": {"modified": True}, "reported": {"reported": "0.34.0"},
              "version": {"version": "0.34.0"}, "platform": {"platform": "other-x86_64"}}
    archive, sha = artifact(tmp_path, **kwargs.get(problem, {}))
    if problem == "digest":
        sha = "0" * 64
    if problem == "zip":
        archive.write_bytes(b"broken archive")
        sha = digest(archive.read_bytes())
    result = invoke(archive, sha)
    assert result.returncode == 2 and not cache.exists(), result.stderr
    assert probe.exists() == (problem == "reported")


@pytest.mark.parametrize("name,mode", [
    ("../escaped", stat.S_IFREG), ("/absolute", stat.S_IFREG), ("_internal/../other", stat.S_IFREG),
    ("_internal\\..\\outside", stat.S_IFREG), ("_internal/link", stat.S_IFLNK), (".rmg-ready", stat.S_IFREG),
])
def test_prepare_rejects_nonportable_or_escaping_entries(isolated, tmp_path, name, mode):
    invoke, cache, probe = isolated
    result = invoke(*artifact(tmp_path, extra=(name, mode | 0o755)))
    assert result.returncode == 2 and not cache.exists() and not probe.exists(), result.stderr
    assert not list(tmp_path.rglob("escaped"))


def test_prepare_respects_occupied_cache_and_lock(isolated, tmp_path):
    invoke, cache, probe = isolated
    package = artifact(tmp_path)
    lock = cache.with_name(cache.name + ".lock")
    lock.mkdir(parents=True)
    assert invoke(*package).returncode == 2 and lock.exists()
    lock.rmdir()
    cache.mkdir()
    sentinel = cache / "user.txt"
    sentinel.write_bytes(b"local data")
    assert invoke(*package).returncode == 2
    assert sentinel.read_bytes() == b"local data" and not probe.exists()


@pytest.mark.skipif(os.name != "posix", reason="Linux mkdir implementation")
def test_lock_survives_mkdir_reporting_existing_directory_as_created(isolated, tmp_path):
    invoke, cache, probe = isolated
    lock = cache.with_name(cache.name + ".lock")
    lock.mkdir(parents=True)
    # Simulate a concurrent EEXIST being reported as success by the userland utility.
    shim = tmp_path / "mkdir"
    shim.write_text('#!/bin/sh\nexec /usr/bin/mkdir -p "$@"\n', encoding="utf-8")
    shim.chmod(0o700)
    script = tmp_path / "contended.sh"
    script.write_text(SCRIPT.read_text(encoding="utf-8").replace("/usr/bin/mkdir", f'"{shim}"'), encoding="utf-8")
    result = invoke(*artifact(tmp_path), script=script)
    assert result.returncode == 2 and "其他准备任务" in result.stderr
    assert lock.is_dir() and not cache.exists() and not probe.exists()


def test_prepare_only_one_concurrent_writer(isolated, tmp_path):
    invoke, cache, probe = isolated
    package = artifact(tmp_path)
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(lambda _: invoke(*package), range(2)))
    assert sorted(r.returncode for r in results) == [0, 2], [r.stderr for r in results]
    assert probe.read_text().splitlines() == ["checked"]
    assert (cache / ".rmg-ready").exists() and not cache.with_name(cache.name + ".lock").exists()


def test_prepare_refuses_cache_beneath_link(isolated, tmp_path):
    invoke, cache, probe = isolated
    real = tmp_path / "other"
    real.mkdir()
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(real), str(cache.parent))
    else:
        cache.parent.symlink_to(real, target_is_directory=True)
    try:
        result = invoke(*artifact(tmp_path))
        assert result.returncode == 2 and not probe.exists(), result.stderr
        assert not list(real.iterdir())
    finally:
        if os.name == "nt":
            cache.parent.rmdir()
        else:
            cache.parent.unlink()


def test_prepare_missing_trusted_tool_fails_before_probe(isolated, tmp_path):
    invoke, cache, probe = isolated
    script = tmp_path / "missing-tool.sh"
    script.write_text(SCRIPT.read_text(encoding="utf-8").replace("/usr/bin/sha256sum", "/missing/sha256sum"),
                      encoding="utf-8", newline="\n")
    result = invoke(*artifact(tmp_path), script=script)
    assert result.returncode == 2 and "sha256sum" in result.stderr
    assert not probe.exists() and not cache.exists()


@pytest.mark.parametrize("method", ["curl", "gh"])
def test_prepare_pins_download_to_official_release_assets(isolated, tmp_path, method):
    invoke, cache, probe = isolated
    script = tmp_path / "local.sh"
    # Override both downloader paths in a private copy. No real network tool
    # or credential store is used, even if the wrong branch is selected.
    code = SCRIPT.read_text(encoding="utf-8")
    for tool in ("curl", "gh"):
        check = f'need "${tool}"'
        assert code.count(check) == 1
        code = code.replace(check, f'{tool}=$STUB_TOOL; {check}')
    script.write_text(code, encoding="utf-8", newline="\n")
    stub = tmp_path / "download.sh"
    stub.write_text(r'''#!/usr/bin/bash
set -eu
echo "internal download diagnostics" >&2
write_hash() { printf '%s  %s\r\n' "$STUB_HASH" "$STUB_ASSET" > "$STUB_ASSET.sha256"; }
if [[ $RMG_SKILL_DOWNLOAD == gh ]]; then
    [[ $GH_HOST == github.com && $GH_PROMPT_DISABLED == 1 ]]
    [[ $* == "release download v0.33.0 --repo github.com/LX-Cel/remote-mng --pattern $STUB_ASSET --pattern $STUB_ASSET.sha256" ]]
    write_hash
    /usr/bin/cp "$STUB_ZIP" "$STUB_ASSET"
else
    [[ $1 == -q && $* == *"--proto =https --proto-redir =https"* ]]
    file=${@:(-2):1}
    [[ ${!#} == "https://github.com/LX-Cel/remote-mng/releases/download/v0.33.0/$file" ]]
    if [[ $file == "$STUB_ASSET.sha256" ]]; then write_hash
    elif [[ $file == "$STUB_ASSET" ]]; then /usr/bin/cp "$STUB_ZIP" "$file"
    else exit 1; fi
fi
''', encoding="utf-8", newline="\n")
    stub.chmod(0o700)
    result = invoke(*artifact(tmp_path), script=script, download=method)
    assert result.returncode == 0 and cache.exists(), result.stderr
    assert not result.stderr and probe.exists()


@pytest.mark.skipif(os.name != "nt", reason="Git Bash can supply extended Win32 paths")
def test_windows_deep_cache_preserves_verified_nested_files(isolated, tmp_path):
    invoke, _, _ = isolated
    cache = tmp_path / "member's 离线目录"
    while len(str(cache)) < 235:
        cache /= "long project"
    cache /= VERSION
    archive, digest_value = artifact(tmp_path)
    result = invoke(archive, digest_value, target=cache)
    assert result.returncode == 0, result.stderr
    assert (cache / "_internal/runtime.txt").read_bytes() == b"module"

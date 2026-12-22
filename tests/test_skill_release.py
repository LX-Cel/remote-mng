"""Exercise the independent Skill release helper with local curl/gh substitutes only."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from test_skill_install import bash_executable

SCRIPT = Path(__file__).parents[1] / "src/remote_mng/assets/claude_skill/remote-mng/scripts/skill-release.sh"
REPO = "LX-Cel/remote-mng"
API = f"https://api.github.com/repos/{REPO}/releases"
MIRROR = "https://intranet.example:8443/tools/remote-mng"
VERSION = "0.109.1"
ASSET = f"remote-mng-{VERSION}-skill.zip"
BYTES = b"PK\x03\x04\r\n\x00\x1a\x9a\xff\n"
SHA = hashlib.sha256(BYTES).hexdigest()
EXPECTED = f"{VERSION}\t{SHA}\t{len(BYTES)}\n"


def release(version=VERSION, **overrides):
    asset = {"name": f"remote-mng-{version}-skill.zip", "digest": f"sha256:{SHA.upper()}", "size": len(BYTES)}
    return {"tag_name": f"v{version}", "draft": False, "assets": [asset], **overrides}


def metadata(**overrides):
    return {"version": VERSION, "sha256": SHA, "size": len(BYTES), **overrides}


STUB = r'''#!/usr/bin/bash
set -eu
printf 'credential-sentinel\n' >&2
printf '%s\n' "$*" >> "$FIXTURES/calls"
if [[ ${RMG_SKILL_DOWNLOAD:-curl} == gh ]]; then
    [[ $GH_HOST == github.com && $GH_PROMPT_DISABLED == 1 && $GH_NO_UPDATE_NOTIFIER == 1 && ! -v GH_REPO ]]
    [[ $GH_TOKEN == credential-sentinel ]]
    case "$1" in
        api) [[ $2 == --hostname && $3 == github.com && $# == 4 ]]; target=$4 ;;
        release) [[ $2 == download && $4 == --repo && $5 == github.com/LX-Cel/remote-mng ]]
            [[ $6 == --pattern && $8 == --output && $9 == - ]]; target=$7 ;;
        *) exit 1 ;;
    esac
else
    [[ ! -v GH_TOKEN && ! -v GITHUB_TOKEN && $1 == -q && $* == *"--proto =https --proto-redir =https"* ]]
    [[ $* == *"--max-filesize 16777216"* && $* != *credential-sentinel* ]]
    if [[ -v RMG_SKILL_MIRROR ]]; then
        [[ $* == *"--location --max-redirs 0"* && $* != *"github.com"* ]]
    fi
    target=${!#}
fi
case "$target" in
    *zip) file=archive ;;
    *'?per_page=100&page=1') file=page1 ;;
    *'?per_page=100&page=2') file=page2 ;;
    *) file=index ;;
esac
/usr/bin/cat "$FIXTURES/$file"
[[ ! -f $FIXTURES/failure ]]
'''


@pytest.fixture
def remote(tmp_path):
    bash = bash_executable()
    home = tmp_path / "user's 目录"
    home.mkdir()
    script = home / "skill-release.sh"
    # Replace both trusted executable paths in a private script copy. No real
    # credential store or network client is reachable from either branch.
    source = SCRIPT.read_text(encoding="utf-8")
    for tool in ("curl", "gh"):
        marker = f'need "${tool}"'
        assert source.count(marker) == 1
        source = source.replace(marker, f'{tool}="$FIXTURES/mock.sh"; {marker}')
    script.write_text(source, encoding="utf-8", newline="\n")
    stub = tmp_path / "mock.sh"
    stub.write_text(STUB, encoding="utf-8", newline="\n")
    stub.chmod(0o700)

    def respond(data, name="index"):
        (tmp_path / name).write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode("utf-8"))

    def invoke(*args, method=None, mirror=None):
        system = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "LANG") if key in os.environ}
        env = dict(system, PATH=str(home), HOME=str(home), USERPROFILE=str(home), TEMP=str(home), TMP=str(home),
                   APPDATA=str(home / "Roaming"), LOCALAPPDATA=str(home / "Local"), FIXTURES=tmp_path.as_posix(),
                   FIXTURE_PYTHON=Path(sys.executable).as_posix(), GH_REPO="unrelated/project",
                   GH_HOST="unrelated.invalid", GH_TOKEN="credential-sentinel",
                   GITHUB_TOKEN="credential-sentinel", MSYS2_ARG_CONV_EXCL="*")
        if method is not None:
            env["RMG_SKILL_DOWNLOAD"] = method
        if mirror is not None:
            env["RMG_SKILL_MIRROR"] = mirror
        result = subprocess.run([bash, "--noprofile", "--norc", script.as_posix(), *args],
                                env=env, cwd=home, capture_output=True, input="", timeout=25,
                                text=True, encoding="utf-8")
        assert "credential-sentinel" not in result.stdout + result.stderr
        if result.returncode:
            assert result.returncode == 2 and not result.stdout and result.stderr.startswith("remote-mng: "), result
        else:
            assert not result.stderr
        return result

    def calls():
        log = tmp_path / "calls"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    yield invoke, respond, calls, home / "package's 测试.zip"
    assert not list(tmp_path.rglob(".rmg-skill-release.*"))


@pytest.mark.parametrize("method", [None, "gh"])
def test_latest_scans_every_page_and_uses_highest_eligible_numeric_preview(remote, method):
    invoke, respond, calls, _ = remote
    first = [release(f"0.8.{n}") for n in range(95)] + [
        release("0.99.99"), release("0.200.1", draft=True), release("2.0.0", assets=[]),
        release("3.0.0", assets=[{"name": "remote-mng-3.0.0-skill.zip", "size": 42}]),
        release("0.9999999999.0"),
    ]
    respond(first, "page1")
    respond([release(prerelease=True), release("09.0.0"), release("0.33.0")], "page2")
    result = invoke("check", "latest", method=method)
    assert result.returncode == 0 and result.stdout == EXPECTED, result
    prefix = "api --hostname github.com repos/LX-Cel/remote-mng/releases" if method else API
    assert len(calls()) == 2
    for number, line in enumerate(calls(), 1):
        assert line.endswith(prefix + f"?per_page=100&page={number}")


@pytest.mark.parametrize("method", [None, "gh", "mirror"])
def test_exact_check_then_pinned_binary_download(remote, method):
    invoke, respond, calls, target = remote
    options = {"mirror": MIRROR + "/"} if method == "mirror" else {"method": method}
    respond(metadata() if method == "mirror" else release())
    result = invoke("check", VERSION, **options)
    assert result.returncode == 0 and result.stdout == EXPECTED, result
    respond(BYTES, "archive")
    result = invoke("fetch", VERSION, SHA.upper(), str(target), **options)
    assert result.returncode == 0 and not result.stdout and target.read_bytes() == BYTES, result
    assert len(calls()) == 2
    if method == "gh":
        assert calls() == [f"api --hostname github.com repos/{REPO}/releases/tags/v{VERSION}",
                           f"release download v{VERSION} --repo github.com/{REPO} --pattern {ASSET} --output -"]
    elif method == "mirror":
        assert calls()[0].endswith(f"{MIRROR}/{VERSION}.json") and calls()[1].endswith(f"{MIRROR}/{ASSET}")
    else:
        assert calls()[0].endswith(f"{API}/tags/v{VERSION}")
        assert calls()[1].endswith(f"https://github.com/{REPO}/releases/download/v{VERSION}/{ASSET}")


def test_mirror_latest_and_failed_transfer_never_fall_back(remote, tmp_path):
    invoke, respond, calls, target = remote
    respond(metadata())
    assert invoke("check", "latest", mirror=MIRROR).stdout == EXPECTED
    assert calls()[0].endswith(f"{MIRROR}/latest.json")
    respond(BYTES, "archive")
    (tmp_path / "failure").touch()
    result = invoke("fetch", VERSION, SHA, target.as_posix(), mirror=MIRROR)
    assert result.returncode and "镜像" in result.stderr and not target.exists()
    assert len(calls()) == 2 and all(MIRROR in line for line in calls())


@pytest.mark.parametrize("mirror", ["", "http://intranet", "https://credential-sentinel@host",
                                   "https://host?token=credential-sentinel", "https://host#credential-sentinel",
                                   "https://host/a/../b", "https://host:65536", "https://host\\other", "https://[x]"])
def test_invalid_mirrors_do_not_contact_any_service(remote, mirror):
    invoke, _, calls, _ = remote
    assert invoke("check", "latest", mirror=mirror).returncode
    assert not calls()


def test_reject_bad_requests_before_network_access(remote):
    invoke, _, calls, target = remote
    assert invoke("check", "latest", method="gh", mirror=MIRROR).returncode
    assert invoke("check", "latest", method="unknown").returncode
    for version in ("1.2", "01.2.3", "2.0.0-beta", "1.2345678910.3", "1.2.3/../private"):
        assert invoke("check", version).returncode
    assert invoke("fetch", VERSION, "0" * 63, str(target)).returncode
    assert invoke("fetch", VERSION, SHA, "file.zip").returncode
    target.write_bytes(b"preserve existing")
    assert invoke("fetch", VERSION, SHA, str(target)).returncode
    assert not calls() and target.read_bytes() == b"preserve existing"


@pytest.mark.parametrize("response", [
    release("0.33.0"), release(assets=[]), release(draft=True), release(draft="false"),
    release(assets=release()["assets"] * 2), release(assets=[{"name": ASSET, "digest": SHA, "size": 123}]),
    release(assets=[{"name": ASSET, "digest": "sha256:" + SHA, "size": "5"}]),
])
def test_exact_check_never_substitutes_a_different_or_unverified_release(remote, response):
    invoke, respond, calls, _ = remote
    respond(response)
    result = invoke("check", VERSION)
    assert result.returncode and "独立 Skill ZIP" in result.stderr and len(calls()) == 1


@pytest.mark.parametrize("response", [
    b"credential-sentinel", [], metadata(size=True), metadata(size=0), metadata(size=16777217),
    metadata(version="0.110.0"), metadata(sha256="0" * 63), metadata(version=VERSION + "\nmore"),
])
def test_malformed_or_drifted_mirror_metadata_is_not_recommended(remote, response):
    invoke, respond, calls, _ = remote
    respond(response)
    assert invoke("check", VERSION, mirror=MIRROR).returncode
    assert len(calls()) == 1


def test_download_refuses_modified_bytes_and_unfinished_or_oversized_responses(remote):
    invoke, respond, _, target = remote
    for data in (BYTES + b"modified", b"", b"x" * 16777217):
        respond(data, "archive")
        result = invoke("fetch", VERSION, SHA, str(target))
        assert result.returncode and not target.exists()


def test_download_can_only_create_a_new_file_once(remote):
    invoke, respond, _, target = remote
    respond(BYTES, "archive")
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(lambda _: invoke("fetch", VERSION, SHA, str(target)), range(2)))
    assert sorted(result.returncode for result in results) == [0, 2]
    assert target.read_bytes() == BYTES


def test_download_rejects_linked_destination_before_contacting_server(remote, tmp_path):
    invoke, respond, calls, _ = remote
    respond(BYTES, "archive")
    link, real = tmp_path / "redirect", tmp_path / "real"
    real.mkdir()
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(real), str(link))
    else:
        link.symlink_to(real, target_is_directory=True)
    try:
        assert invoke("fetch", VERSION, SHA, str(link / ASSET)).returncode
        assert not calls() and not list(real.iterdir())
    finally:
        if os.name == "nt":
            link.rmdir()
        else:
            link.unlink()


@pytest.mark.skipif(os.name != "nt", reason="Linux already exercises the Python parser natively")
def test_python_parser_returns_the_same_records_in_git_bash(remote):
    invoke, respond, _, target = remote
    script = target.parent / "skill-release.sh"
    source = script.read_text(encoding="utf-8").replace("/usr/bin/python3", '"$FIXTURE_PYTHON"')
    script.write_text("OSTYPE=linux-gnu\n" + source, encoding="utf-8", newline="\n")
    respond([release("0.99.9"), release(prerelease=True), release("1.0.0", draft=True)], "page1")
    assert invoke("check", "latest").stdout == EXPECTED
    respond(release())
    assert invoke("check", VERSION, method="gh").stdout == EXPECTED
    respond(metadata())
    assert invoke("check", "latest", mirror=MIRROR).stdout == EXPECTED
    respond(metadata(size=True))
    assert invoke("check", "latest", mirror=MIRROR).returncode

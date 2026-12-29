"""Bind the bootstrap helpers to one reviewed signing key and release source."""
from __future__ import annotations

import base64
import shlex
from textwrap import indent

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .metadata import directory_path, invalid, source_type


def substitute(source, marker, replacement):
    if marker not in source:
        raise invalid("This upstream companion template needs a compatible distribution builder")
    return source.replace(marker, replacement)


def region(source, start, end, replacement):
    begin = source.find(start)
    finish = source.find(end, begin + len(start))
    if min(begin, finish) < 0:
        raise invalid("This upstream companion template needs a compatible distribution builder")
    return source[:begin] + replacement + source[finish:]


def _verify(profile):
    public = Ed25519PublicKey.from_public_bytes(base64.b64decode(profile["publicKey"], validate=True))
    key = public.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    return '''openssl=/usr/bin/openssl
if [[ $OSTYPE == @(msys|cygwin)* && ! -x $openssl ]]; then openssl=/mingw64/bin/openssl; fi
need "$openssl" 'OpenSSL 3'
unset OPENSSL_CONF OPENSSL_MODULES OPENSSL_ENGINES
printf '%s\\n' ''' + " ".join(shlex.quote(line) for line in key.decode("ascii").splitlines()) + ''' > release.pem
"$openssl" pkeyutl -verify -rawin -pubin -inkey release.pem -in record -sigfile signature \\
    > /dev/null 2>&1 || fail '发行签名不匹配，请保留当前版本并重新核对来源。'
'''


def _request(source):
    kind = source_type(source)
    if kind == "directory":
        path = directory_path(source)
        operator = "!=" if path.startswith("/") else "=="
        return ("    [[ $OSTYPE " + operator + " @(msys|cygwin)* ]] || return 1\n"
                '    /usr/bin/cat -- ' + shlex.quote(path) + '/"$1"\n')
    if kind == "github":
        return '    local repository=' + shlex.quote(source[7:]) + '''
    local route=latest/download
    if [[ $wanted != latest ]]; then route=download/v$wanted; fi
    if [[ $method == gh ]]; then
        local args=()
        if [[ $wanted != latest ]]; then args+=("v$wanted"); fi
        "$gh" release download "${args[@]}" --repo "github.com/$repository" --pattern "$1" --output -
        return
    fi
    "$curl" -q --proto '=https' --proto-redir '=https' --location --globoff --fail --silent \\
        --max-filesize "$limit" --connect-timeout 15 --max-time 300 \\
        -- "https://github.com/$repository/releases/$route/$1"
'''
    proto = "=http" if source.startswith("http:") else "=https"
    return ('    "$curl" -q --proto ' + proto + ' --globoff --fail --silent --connect-timeout 15 '
            '--max-time 300 --max-filesize "$limit" -- ' + shlex.quote(source.rstrip("/")) + '/"$1"\n')


def _network(source):
    return ('method=${RMG_SKILL_DOWNLOAD:-curl}\n' if source_type(source) == "github" else 'method=curl\n')


def skill_release(script, profile):
    source = profile["source"]
    kind = source_type(source)
    if kind == "offline":
        return "#!/usr/bin/env bash\nprintf '%s\\n' '此发行只接受离线 Skill 更新。' >&2\nexit 2\n"
    script = region(script, "repo=LX-Cel/remote-mng", "case $OSTYPE in", _network(source) + "mirror=pinned\n")
    if kind == "directory":
        script = region(script, "case $method in", "check_destination() {", "")
    script = region(script, "request() {", "download() {", "request() {\n" + _request(source) + "}\n\n")
    script = region(script, "    if [[ -n $mirror ]]; then\n        kind=mirror", "    parse_index <",
                    '''    kind=mirror
    download "$wanted.json"
    /usr/bin/mv -- payload record
    download "$wanted.json.sig"
    /usr/bin/mv -- payload signature
''' + indent(_verify(profile), "    ") + '''    /usr/bin/mv -- record payload
''')
    return substitute(script, '"$stage/payload" "$stage/records"',
                          '"$stage/payload" "$stage/records" "$stage/record" "$stage/signature" "$stage/release.pem"')


def prepare(script, profile, digests):
    """A packaged Skill pins exact hashes. A locally exported Skill authenticates a detached digest."""
    source = profile["source"]
    kind = source_type(source)
    if kind == "offline":
        download = "    fail '此发行只接受已核验的离线 ZIP。'\n"
    else:
        download = ""
        if kind != "directory":
            download = _network(source) + "limit=2147483648\n"
        if kind == "github":
            download += "wanted=$version\n"
        download += "request() {\n" + _request(source) + "}\n"
        if kind != "directory":
            download += '''case $method in
    curl)
        curl=/usr/bin/curl
        if [[ $OSTYPE == @(msys|cygwin)* ]]; then
            curl=/ucrt64/bin/curl
            if [[ ! -x $curl ]]; then curl=/mingw64/bin/curl; fi
        fi
        need "$curl" curl
        unset GH_TOKEN GITHUB_TOKEN
        ;;
    gh)
        gh=/usr/bin/gh
        if [[ $OSTYPE == @(msys|cygwin)* ]]; then gh="${PROGRAMFILES:-C:/Program Files}/GitHub CLI/gh.exe"; fi
        need "$gh" 'GitHub CLI'
        export GH_HOST=github.com GH_PROMPT_DISABLED=1 GH_NO_UPDATE_NOTIFIER=1
        unset GH_REPO GH_DEBUG GH_FORCE_TTY
        ;;
    *) fail '请选择 curl 或 gh。' ;;
esac
'''
        if digests:
            download += "expected=''\n"
        else:
            download += '''request "$asset.sha256" < /dev/null 2> /dev/null | /usr/bin/head -c 1024 > record || fail '无法读取校验值。'
request "$asset.sha256.sig" < /dev/null 2> /dev/null | /usr/bin/head -c 1024 > signature || fail '无法读取签名。'
''' + _verify(profile) + '''read -r expected filename < record || fail '校验记录不完整。'
[[ $filename == "$asset" ]] || fail '校验值与平台或版本不符。'
'''
        download += '''request "$asset" < /dev/null 2> /dev/null | /usr/bin/head -c 2147483649 > incoming ||
    fail '无法读取指定发行源。'
/usr/bin/mv -- incoming "$asset"
'''
        download = indent(download, "    ")
    script = region(script, "    case ${RMG_SKILL_DOWNLOAD:-curl} in", "fi\nhash() {", download)
    if digests:
        cases = "\n".join(f"    {platform}) pinned={digest} ;;" for platform, digest in sorted(digests.items()))
        select = "case $platform in\n" + cases + "\n    *) fail '此发行没有提供当前平台。' ;;\nesac\n"
        script = substitute(script, "hash() {", select + '''if [[ -n $expected && ${expected,,} != "$pinned" ]]; then fail '摘要与指定版本不同。'; fi
expected=$pinned
hash() {''')
    return script

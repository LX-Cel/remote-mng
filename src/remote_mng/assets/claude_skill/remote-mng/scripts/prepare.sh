#!/usr/bin/env bash
# Prepare one verified CLI. The caller owns the cache location and reuse policy.
set -euo pipefail
umask 077
# Git Bash without a locale can mistake UTF-8 path bytes for control characters.
if [[ $OSTYPE == @(msys|cygwin)* ]]; then export LC_ALL=C.UTF-8; fi
export MSYS2_ARG_CONV_EXCL='*'
unset CDPATH PYTHONPATH PYTHONHOME
fail() {
    printf 'remote-mng: %s\n' "$1" >&2
    exit 2
}
need() { [[ -x $1 && -f $1 ]] || fail "缺少工具 $2，请先在本机安装。"; }

[[ $# == 2 || ($# == 5 && $3 == --offline) ]] || fail '用法：prepare.sh VERSION CACHE_DIR [--offline ZIP SHA256]'
version=$1
[[ $version =~ ^[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}([-+][a-zA-Z0-9.-]+)?$ ]] || fail '仅接受精确版本号。'
case $OSTYPE in
    linux*)
        platform=linux-x86_64
        exe=rmg
        need /usr/bin/python3 python3
        ;;
    msys* | cygwin*)
        platform=windows-x86_64
        exe=rmg.exe
        ps="${SYSTEMROOT:-C:/Windows}/System32/WindowsPowerShell/v1.0/powershell.exe"
        need "$ps" 'Windows PowerShell'
        need /usr/bin/cygpath 'Git Bash (cygpath)'
        ;;
    *) fail '仅支持 x86_64 Linux、WSL 或 Windows Git Bash。' ;;
esac
[[ $(/usr/bin/uname -m) == x86_64 ]] || fail '当前系统不是 x86_64。'
need /usr/bin/sha256sum sha256sum
asset="remote-mng-$version-$platform.zip"

absolute() {
    local path=$1
    if [[ $OSTYPE == @(msys|cygwin)* ]]; then
        path=${path//\\//}
        if [[ $path == [a-zA-Z]:/* ]]; then path=$(/usr/bin/cygpath -u "$path"); fi
    fi
    [[ $path == /* && $path != //* && $path != */ && ! $path =~ [[:cntrl:]] &&
        /$path/ != */../* && /$path/ != */./* ]] || fail '请使用本机绝对路径。'
    printf '%s' "$path"
}
cache=$(absolute "$2")
parent=${cache%/*}
[[ -n $parent ]] || fail '缓存目录必须位于本机子目录。'
check_cache() {
    local p=$cache
    while [[ -n $p ]]; do
        [[ ! -L $p ]] || fail '缓存路径含链接，已停止。'
        p=${p%/*}
    done
    [[ ! -e $cache ]] || fail '缓存目录已存在，未覆盖。'
}
check_cache
/usr/bin/mkdir -p -- "$parent" || fail '无法创建本机缓存目录。'
lock=$cache.lock
acquire_lock() {
    # Some Linux mkdir implementations report success to both contenders.
    # Use the same exclusive mkdir syscall and directory as older clients.
    if [[ $OSTYPE == linux* ]]; then
        /usr/bin/python3 -I -B -S -c 'import os, sys; os.mkdir(sys.argv[1], 0o700)' "$lock"
    else
        /usr/bin/mkdir -- "$lock"
    fi
}
acquire_lock 2> /dev/null || fail '缓存正由其他准备任务使用，请稍后重试。'
stage=
cleanup() {
    cd -- / || return
    if [[ -n $stage ]]; then /usr/bin/rm -rf -- "$stage"; fi
    /usr/bin/rmdir -- "$lock"
}
trap cleanup EXIT
trap 'exit 2' INT TERM HUP
check_cache
stage=$(/usr/bin/mktemp -d -- "$parent/.rmg-prepare.XXXXXXXX")
cd -- "$stage"
if [[ $# == 5 ]]; then
    source_zip=$(absolute "$4")
    expected=$5
    [[ -f $source_zip && ! -L $source_zip ]] || fail '离线 ZIP 必须是本机普通文件。'
    /usr/bin/cp -- "$source_zip" "$asset" || fail '无法读取离线 ZIP。'
else
    case ${RMG_SKILL_DOWNLOAD:-curl} in
        curl)
            curl=/usr/bin/curl
            if [[ $OSTYPE == @(msys|cygwin)* ]]; then
                curl=/ucrt64/bin/curl
                if [[ ! -x $curl ]]; then curl=/mingw64/bin/curl; fi
            fi
            need "$curl" curl
            for file in "$asset.sha256" "$asset"; do
                "$curl" -q --proto '=https' --proto-redir '=https' --fail --silent --location \
                    --connect-timeout 15 --max-time 300 --output "$file" \
                    "https://github.com/LX-Cel/remote-mng/releases/download/v$version/$file" \
                    < /dev/null 2> /dev/null || fail '下载失败。私有仓库请设置 RMG_SKILL_DOWNLOAD=gh 或使用 --offline。'
            done
            ;;
        gh)
            gh=/usr/bin/gh
            if [[ $OSTYPE == @(msys|cygwin)* ]]; then
                gh="${PROGRAMFILES:-C:/Program Files}/GitHub CLI/gh.exe"
            elif [[ ! -x $gh ]]; then gh=/usr/local/bin/gh; fi
            need "$gh" 'GitHub CLI'
            GH_HOST=github.com GH_PROMPT_DISABLED=1 GH_NO_UPDATE_NOTIFIER=1 \
                "$gh" release download "v$version" --repo github.com/LX-Cel/remote-mng \
                --pattern "$asset" --pattern "$asset.sha256" < /dev/null > /dev/null 2>&1 ||
                fail '下载失败。请核对 gh 的 GitHub 登录和仓库权限，或使用 --offline。'
            ;;
        *) fail 'RMG_SKILL_DOWNLOAD 仅支持 curl 或 gh。' ;;
    esac
    read -r expected filename < "$asset.sha256" || fail '无法读取发行包校验文件。'
    [[ ${filename%$'\r'} == "$asset" ]] || fail '校验文件与发行包不匹配。'
fi
hash() {
    local sum
    sum=$(/usr/bin/sha256sum < "$1") || exit 2
    printf '%s' "${sum:0:64}"
}
[[ $expected =~ ^[0-9a-fA-F]{64}$ && $(hash "$asset") == "${expected,,}" ]] || fail 'ZIP 的 SHA-256 不匹配，未运行任何包内程序。'

# Release ZIPs contain only regular files, listed in rmg-release.json. Never
# restore archive links or device files. Extract exclusively into a fresh tree.
unpack() {
    if [[ $OSTYPE == @(msys|cygwin)* ]]; then
        local code
        IFS= read -r -d '' code << 'PS' || :
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [IO.Compression.ZipFile]::OpenRead($env:RMG_ZIP)
$root = [IO.Path]::Combine([IO.Path]::GetDirectoryName($env:RMG_ZIP), "files")
$sum = [Security.Cryptography.SHA256]::Create()
$actual = @{}
$total = 0L
$buffer = New-Object byte[] 1048576
if ($zip.Entries.Count -gt 30000) { throw "limit" }
foreach ($entry in $zip.Entries) {
    $name = $entry.FullName
    $total += $entry.Length
    $kind = ($entry.ExternalAttributes -shr 16) -band 0xf000
    if ($kind -notin 0,0x8000 -or ($entry.ExternalAttributes -band 0x400) -or $total -gt 2147483648 -or
        $name -match "[\\:\x00-\x1f*?<>|\x22]|(^|/)(/|$)|[. ](/|$)|(^|/)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])([./]|$)" -or
        $name -eq ".rmg-ready" -or ($name -eq "rmg-release.json" -and $entry.Length -gt 8388608)) { throw "entry" }
    # Extended Win32 paths do not normalize forward slashes. Translate only after validation.
    $path = [IO.Path]::Combine($root, $name.Replace("/", "\"))
    [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($path))
    $output = [IO.File]::Open($path, "CreateNew", "Write")
    $stream = $entry.Open()
    try {
        while (($length = $stream.Read($buffer, 0, $buffer.Length)) -gt 0) {
            if ($output.Position + $length -gt $entry.Length) { throw "size" }
            $output.Write($buffer, 0, $length)
        }
        if ($output.Position -ne $entry.Length) { throw "size" }
    } finally { $stream.Dispose(); $output.Dispose() }
    if ($name -cne "rmg-release.json") {
        $stream = [IO.File]::OpenRead($path)
        try { $actual.Add($name, [BitConverter]::ToString($sum.ComputeHash($stream)).Replace("-", "")) }
        finally { $stream.Dispose() }
    }
}
$zip.Dispose()
$m = ConvertFrom-Json ([IO.File]::ReadAllText([IO.Path]::Combine($root, "rmg-release.json")))
if ($m.format -ne 1 -or $m.product -cne "remote-mng" -or $m.version -cne $env:RMG_VERSION -or
    $m.platform -cne "windows-x86_64" -or $m.executable -cne "rmg.exe" -or
    !$actual.ContainsKey("rmg.exe")) { throw "release" }
foreach ($file in $m.files.PSObject.Properties) {
    if (!$actual.ContainsKey($file.Name) -or $actual[$file.Name] -ne $file.Value) { throw "digest" }
    $actual.Remove($file.Name)
}
if ($actual.Count) { throw "inventory" }
PS
        local zip
        zip=$(/usr/bin/cygpath -aw "$asset") || fail '无法确定离线包路径。'
        # Git Bash cannot start a native process from a long Win32 working directory.
        (
            cd -- / || exit 2
            RMG_ZIP=$zip RMG_VERSION=$version "$ps" -NoLogo -NoProfile -NonInteractive -Command "$code"
        )
    else
        /usr/bin/python3 -I -B - "$asset" "$version" << 'PY'
import hashlib, json, pathlib, re, stat, sys, zipfile

actual = {}
with zipfile.ZipFile(sys.argv[1]) as archive:
    entries = archive.infolist()
    if len(entries) > 30000 or sum(e.file_size for e in entries) > 2**31:
        sys.exit(2)
    seen = set()
    for e in entries:
        name = e.filename
        path = pathlib.PurePosixPath(name)
        if (not path.parts or path.is_absolute() or ".." in path.parts or str(path) != name or
                e.orig_filename != name or re.search(r"[\\:\x00-\x1f]", name) or
                stat.S_IFMT(e.external_attr >> 16) not in (0, stat.S_IFREG) or
                name.casefold() in seen or name == ".rmg-ready" or
                (name == "rmg-release.json" and e.file_size > 8*1024*1024)):
            sys.exit(2)
        seen.add(name.casefold())
        dest = pathlib.Path("files") / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        with archive.open(e) as src, dest.open("xb") as dst:
            while block := src.read(1024*1024):
                digest.update(block)
                dst.write(block)
        if e.external_attr >> 16 & 0o111:
            dest.chmod(0o700)
        if name != "rmg-release.json":
            actual[name] = digest.hexdigest()
m = json.loads(pathlib.Path("files/rmg-release.json").read_bytes())
if (m["format"] != 1 or m["product"] != "remote-mng" or m["version"] != sys.argv[2] or
        m["platform"] != "linux-x86_64" or m["executable"] != "rmg" or "rmg" not in actual or m["files"] != actual):
    sys.exit(2)
PY
    fi
}
unpack < /dev/null > /dev/null 2>&1 || fail '发行包格式、平台、版本或文件校验不符。'
/usr/bin/chmod 700 "files/$exe"
digest=$(hash "files/$exe")
reported=$(cd -- / && "$stage/files/$exe" --version < /dev/null 2> /dev/null) || fail '无法运行发行包的版本检查。'
[[ ${reported%$'\r'} == "remote-mng $version" ]] || fail 'CLI 报告的版本与要求不一致。'
printf '%s\n' "$digest" > files/.rmg-ready
check_cache
cd -- "$parent"
if ! /usr/bin/mv -nT -- "$stage/files" "$cache" || [[ -d $stage/files ]]; then
    fail '无法原子创建缓存，未覆盖已有内容。'
fi

#!/usr/bin/bash
# Read metadata or fetch one pinned Skill archive, without running any downloaded content.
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

part='(0|[1-9][0-9]{0,8})'
valid_version() { [[ $1 =~ ^$part\.$part\.$part$ ]]; }
[[ ($# == 2 && $1 == check) || ($# == 4 && $1 == fetch) ]] ||
    fail '用法：skill-release.sh check latest|X.Y.Z 或 fetch X.Y.Z SHA256 ZIP绝对路径'
action=$1
wanted=$2
if [[ $action != check || $wanted != latest ]]; then
    valid_version "$wanted" || fail '请指定精确版本 X.Y.Z，每段最多 9 位，不加前导零。'
fi
limit=16777216
repo=LX-Cel/remote-mng
method=${RMG_SKILL_DOWNLOAD:-curl}
mirror=
if [[ -v RMG_SKILL_MIRROR ]]; then
    # A static mirror is a separate, explicitly trusted source. Never use gh,
    # send authorization headers, follow redirects, or fall back to GitHub.
    [[ $method == curl ]] || fail '内网镜像仅支持 curl，请取消 RMG_SKILL_DOWNLOAD=gh。'
    mirror=${RMG_SKILL_MIRROR%/}
    host='([A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)'
    pattern="^https://$host(\.$host)*(:([1-9][0-9]{0,4}))?(/[A-Za-z0-9._~-]+)*$"
    if [[ ! $mirror =~ $pattern || /$mirror/ == */../* || /$mirror/ == */./* ]] ||
        ((${BASH_REMATCH[7]:-0} > 65535)); then
        fail 'RMG_SKILL_MIRROR 须为 HTTPS 目录，不得含凭据、查询参数或片段。'
    fi
fi
case $OSTYPE in
    linux*) need /usr/bin/python3 python3 ;;
    msys* | cygwin*)
        ps="${SYSTEMROOT:-C:/Windows}/System32/WindowsPowerShell/v1.0/powershell.exe"
        need "$ps" 'Windows PowerShell'
        need /usr/bin/cygpath 'Git Bash (cygpath)'
        ;;
    *) fail '仅支持 Linux、WSL 或 Windows Git Bash。' ;;
esac
case $method in
    curl)
        curl=/usr/bin/curl
        if [[ $OSTYPE == @(msys|cygwin)* ]]; then
            curl=/ucrt64/bin/curl
            if [[ ! -x $curl ]]; then curl=/mingw64/bin/curl; fi
        fi
        need "$curl" curl
        unset GH_TOKEN GITHUB_TOKEN GH_ENTERPRISE_TOKEN GITHUB_ENTERPRISE_TOKEN
        ;;
    gh)
        gh=/usr/bin/gh
        if [[ $OSTYPE == @(msys|cygwin)* ]]; then
            gh="${PROGRAMFILES:-C:/Program Files}/GitHub CLI/gh.exe"
        elif [[ ! -x $gh ]]; then gh=/usr/local/bin/gh; fi
        need "$gh" 'GitHub CLI'
        export GH_HOST=github.com GH_PROMPT_DISABLED=1 GH_NO_UPDATE_NOTIFIER=1 GH_NO_EXTENSION_UPDATE_NOTIFIER=1
        unset GH_DEBUG GH_REPO GH_FORCE_TTY
        ;;
    *) fail 'RMG_SKILL_DOWNLOAD 仅支持 curl 或 gh。' ;;
esac

check_destination() {
    local p=$destination
    while [[ -n $p ]]; do
        [[ ! -L $p ]] || fail 'ZIP 保存路径含链接，已停止。'
        p=${p%/*}
    done
    [[ -d $parent && ! -e $destination ]] || fail '请指定已有本机目录中的新 ZIP 文件，不会覆盖已有文件。'
}
parent=/tmp
if [[ $action == fetch ]]; then
    need /usr/bin/sha256sum sha256sum
    [[ $3 =~ ^[a-fA-F0-9]{64}$ ]] || fail '请提供查询结果中的完整 SHA-256。'
    expected=${3,,}
    destination=$4
    if [[ $OSTYPE == @(msys|cygwin)* ]]; then
        destination=${destination//\\//}
        [[ /$destination/ != */../* && /$destination/ != */./* ]] || fail 'ZIP 路径须规范化。'
        if [[ $destination == [a-zA-Z]:/* ]]; then
            destination=$(/usr/bin/cygpath -u "$destination") || fail '无法读取 ZIP 保存路径。'
        fi
        [[ $destination != *:* ]] || fail '请使用本机普通文件路径。'
    fi
    [[ $destination == /* && $destination != *//* && $destination != */ &&
        ! $destination =~ [[:cntrl:]] && /$destination/ != */../* && /$destination/ != */./* ]] ||
        fail '请使用本机 ZIP 绝对路径。'
    parent=${destination%/*}
    check_destination
fi
stage=$(/usr/bin/mktemp -d -- "$parent/.rmg-skill-release.XXXXXXXX" 2> /dev/null) || fail '无法创建临时目录。'
cleanup() {
    cd -- / || return
    /usr/bin/rm -f -- "$stage/payload" "$stage/records"
    /usr/bin/rmdir -- "$stage"
}
trap cleanup EXIT
trap 'exit 2' INT TERM HUP
cd -- "$stage" || fail '无法进入临时目录。'

request() {
    local endpoint=$1 redirects=0
    if [[ $method == gh ]]; then
        if [[ $action == check ]]; then
            "$gh" api --hostname github.com "repos/$repo/releases$endpoint"
        else
            "$gh" release download "v$wanted" --repo "github.com/$repo" --pattern "$asset" --output -
        fi
        return
    fi
    if [[ -n $mirror ]]; then
        endpoint="$mirror/$endpoint"
    elif [[ $action == check ]]; then
        endpoint="https://api.github.com/repos/$repo/releases$endpoint"
    else
        endpoint="https://github.com/$repo/releases/download/v$wanted/$asset"
        redirects=5
    fi
    "$curl" -q --proto '=https' --proto-redir '=https' --globoff --fail --silent \
        --location --max-redirs "$redirects" --connect-timeout 15 --max-time 120 \
        --max-filesize "$limit" -- "$endpoint"
}

download() {
    # Cap even chunked responses and gh stdout. Never relay tool diagnostics,
    # error bodies or credentials into the caller's status channel.
    if ! request "$1" < /dev/null 2> /dev/null | /usr/bin/head -c "$((limit + 1))" > payload; then
        if [[ -n $mirror ]]; then fail '镜像读取失败，请核对内网地址、版本或文件大小。'; fi
        if [[ $method == gh ]]; then fail 'GitHub 读取失败，请核对版本、gh 登录和仓库权限。'; fi
        fail 'GitHub 读取失败，请核对版本和网络。私有仓库请设置 RMG_SKILL_DOWNLOAD=gh。'
    fi
    local size
    size=$(/usr/bin/wc -c < payload)
    ((size > 0 && size <= limit)) || fail '下载内容为空或超出大小限制。'
}

if [[ $action == fetch ]]; then
    asset="remote-mng-$wanted-skill.zip"
    download "$asset"
    hash=$(/usr/bin/sha256sum < payload) || fail '无法计算 ZIP 校验值。'
    [[ ${hash%% *} == "$expected" ]] || fail 'Skill ZIP 的 SHA-256 与已确认的值不符，请重新检查版本。'
    check_destination
    # Same-directory staging and exclusive creation, even if a second caller races us.
    /usr/bin/ln -T -- payload "$destination" 2> /dev/null || fail '无法新建 ZIP，未覆盖目标文件。'
    exit 0
fi

# Emit only type-checked ASCII fields. GitHub prereleases are eligible; draft
# releases, CLI-only older versions and incomplete uploads are not.
parse_index() {
    if [[ $OSTYPE == @(msys|cygwin)* ]]; then
        local code
        IFS= read -r -d '' code << 'PS' || :
$ErrorActionPreference = "Stop"
$raw = [IO.File]::ReadAllText("payload", [Text.UTF8Encoding]::new($false, $true)).Trim()
$list = $env:INDEX_KIND -ceq "list"
if (($list -and !$raw.StartsWith("[")) -or (!$list -and !$raw.StartsWith("{"))) { throw "shape" }
$rows = ConvertFrom-Json -InputObject $raw
function Emit-Asset($version, $digest, $size) {
    if ($version -is [string] -and $version -cmatch "\A[0-9.]{5,29}\z" -and
        $digest -is [string] -and $digest -cmatch "\A[0-9a-fA-F]{64}\z" -and
        ($size -is [int] -or $size -is [long]) -and $size -gt 0 -and $size -le 16777216) {
        [Console]::WriteLine("$version $digest $size")
    }
}
foreach ($row in $rows) {
    if ($env:INDEX_KIND -ceq "mirror") {
        Emit-Asset $row.version $row.sha256 $row.size
        continue
    }
    if ($row.draft -isnot [bool] -or $row.draft -or $row.tag_name -isnot [string] -or
        $row.tag_name -cnotmatch "\Av[0-9.]{5,29}\z" -or $row.assets -isnot [array]) { continue }
    $version = $row.tag_name.Substring(1)
    $asset = @($row.assets | Where-Object { $_.name -is [string] -and $_.name -ceq "remote-mng-$version-skill.zip" })
    if ($asset.Count -ne 1 -or $asset[0].digest -isnot [string] -or
        $asset[0].digest -cnotmatch "\Asha256:[0-9a-fA-F]{64}\z") { continue }
    Emit-Asset $version $asset[0].digest.Substring(7) $asset[0].size
}
if ($list -and @($rows).Count -ge 100) { [Console]::WriteLine("more") }
PS
        INDEX_KIND=$kind "$ps" -NoLogo -NoProfile -NonInteractive -Command "$code"
    else
        /usr/bin/python3 -I -B -S - "$kind" << 'PY'
import json, re, sys

kind = sys.argv[1]
with open("payload", encoding="utf-8-sig") as source:
    data = json.load(source)
if not isinstance(data, list if kind == "list" else dict):
    sys.exit(2)
rows = data if kind == "list" else [data]
for row in rows:
    if not isinstance(row, dict):
        continue
    if kind == "mirror":
        version, digest, size = row.get("version"), row.get("sha256"), row.get("size")
    else:
        tag, assets = row.get("tag_name"), row.get("assets")
        if (row.get("draft") is not False or not isinstance(tag, str) or not tag.startswith("v")
                or not isinstance(assets, list)):
            continue
        version = tag[1:]
        found = [a for a in assets if isinstance(a, dict) and a.get("name") == f"remote-mng-{version}-skill.zip"]
        if len(found) != 1:
            continue
        digest, size = found[0].get("digest"), found[0].get("size")
        if not isinstance(digest, str) or not digest.startswith("sha256:"):
            continue
        digest = digest[7:]
    if (isinstance(version, str) and re.fullmatch(r"[0-9.]{5,29}", version)
            and isinstance(digest, str) and re.fullmatch(r"[0-9a-fA-F]{64}", digest)
            and type(size) is int and 0 < size <= 16777216):
        print(version, digest, size)
if kind == "list" and len(rows) >= 100:
    print("more")
PY
    fi
}

# /latest excludes previews and GitHub page order is not semantic version order.
# Scan every page, failing closed on a truncated query instead of recommending a downgrade.
best=
page=1
while :; do
    if [[ -n $mirror ]]; then
        kind=mirror
        download "$wanted.json"
    elif [[ $wanted == latest ]]; then
        kind=list
        download "?per_page=100&page=$page"
    else
        kind=tag
        download "/tags/v$wanted"
    fi
    parse_index < /dev/null > records 2> /dev/null || fail '无法解析 Skill 发行索引，请核对来源和格式。'
    more=false
    while read -r version digest size; do
        if [[ ${version%$'\r'} == more ]]; then
            more=true
            continue
        fi
        valid_version "$version" || continue
        [[ $wanted == latest || $version == "$wanted" ]] || continue
        IFS=. read -r major minor patch <<< "$version"
        printf -v rank '%09d%09d%09d' "$major" "$minor" "$patch"
        if [[ $rank > $best ]]; then
            best=$rank
            selection="$version"$'\t'"${digest,,}"$'\t'"${size%$'\r'}"
        fi
    done < records
    $more || break
    ((++page <= 100)) || fail '发行记录过多，无法确认最新版本，请指定精确版本。'
done
[[ -n $best ]] || fail '未找到符合版本且带 SHA-256 和有效大小的独立 Skill ZIP。旧版本可能只提供 CLI，请核对发行记录。'
printf '%s\n' "$selection"

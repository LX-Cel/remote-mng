#!/usr/bin/env bash
# Project launcher. Personal installs replace this with their bound command.
set -eu
export MSYS2_ARG_CONV_EXCL='*'
unset PYTHONPATH
export PYTHONSAFEPATH=1 PYTHONIOENCODING=utf-8
minimum='{{RMG_MINIMUM_VERSION}}'

fail() {
    printf 'remote-mng: %s\n' "$1" >&2
    printf '项目要求 remote-mng %s 或更高版本。可将 RMG_CLI 设为可信 rmg 入口的绝对路径。\n' "$minimum" >&2
    exit 2
}

missing() {
    printf 'RMG_SKILL_NEEDS_CLI: 经授权后使用同一入口单独运行 --prepare，获取指定版本 %s。\n' "$minimum" >&2
    fail "$1"
}

# Only an explicit preparation request may download. It takes no business
# arguments and cannot install over a system CLI, profile or running manager.
prepare=false
if [[ ${1-} == --prepare ]]; then
    shift
    prepare=true
    if (($# != 0)) && ! [[ $# == 3 && $1 == --offline && $3 =~ ^[0-9a-fA-F]{64}$ ]]; then
        fail '用法：--prepare [--offline ZIP绝对路径 SHA256]'
    fi
    [[ ! -v RMG_CLI ]] || fail '已指定 RMG_CLI，请核对该入口。'
fi
scripts=$(CDPATH='' cd -P -- "${BASH_SOURCE[0]%/*}" && pwd -P) || fail '无法确定 Skill 目录。'
project=${scripts%/*}
if [[ $project == */.claude/skills/remote-mng ]]; then
    root=${project%/.claude/skills/remote-mng}
    if [[ -n $root && ! $root -ef $HOME ]]; then project=$root; fi
fi

outside_project() {
    local parent=$1
    # Git Bash may preserve aliases and alternate casing in pwd -P.
    while [[ $parent == */* ]]; do
        [[ ! $parent -ef $project ]] || fail "$2"
        parent=${parent%/*}
    done
}

check_storage() {
    local part=$1
    outside_project "$part" "禁止将项目目录用作$2。"
    while [[ -n $part ]]; do
        [[ ! -L $part ]] || fail "$2不能是链接。"
        part=${part%/*}
    done
}

cli=
cached=false
if [[ -v RMG_CLI ]]; then
    cli=$RMG_CLI
    if [[ $OSTYPE == @(msys|cygwin)* ]]; then cli=${cli//\\//}; fi
else
    if [[ $OSTYPE == @(msys|cygwin)* ]]; then
        platform=windows-x86_64
        program=rmg.exe
        storage=${RMG_SKILL_HOME:-${LOCALAPPDATA:-$HOME}/remote-mng-skill}
        [[ $storage == /* || $storage == [a-zA-Z]:[\\/]* ]] || fail 'Skill 存储位置须为绝对路径。'
        storage=$(/usr/bin/cygpath -au "$storage") || fail '无法读取 Skill 存储位置。'
    else
        platform=linux-x86_64
        program=rmg
        storage=${RMG_SKILL_HOME:-$HOME/.local/share/remote-mng-skill}
    fi
    [[ $storage == /* && $storage != / && $storage != *'/../'* && $storage != */.. ]] || fail 'Skill 存储位置须为绝对路径。'
    cache=$storage/runtimes/$platform/$minimum
    if $prepare || [[ -e $cache || -L $cache ]]; then
        [[ $minimum =~ ^[0-9]+\.[0-9]+\.[0-9]+([-+][A-Za-z0-9.-]+)?$ ]] || fail '未指定有效的发行版本。'
        check_storage "$cache" 程序缓存目录
        if [[ -z ${RMG_HOME-} ]]; then
            export RMG_HOME=$storage/state/$platform/$minimum
            check_storage "$RMG_HOME" 状态目录
            if [[ $OSTYPE == @(msys|cygwin)* ]]; then RMG_HOME=$(/usr/bin/cygpath -am "$RMG_HOME"); fi
        fi
        if [[ ! -e $cache ]]; then
            /usr/bin/bash "$scripts/prepare.sh" "$minimum" "$cache" "$@" < /dev/null
        fi
        cli=$cache/$program
        marker=$cache/.rmg-ready
        [[ -f $marker && ! -L $marker && -f $cli && ! -L $cli ]] || fail '程序缓存不完整，已停止。'
        expected=$(< "$marker")
        actual_hash=$(/usr/bin/sha256sum < "$cli") || fail '无法核对缓存程序。'
        [[ $expected =~ ^[0-9a-f]{64}$ && ${actual_hash%% *} == "$expected" ]] || fail '缓存程序校验失败，已停止。'
        cached=true
    fi
fi
if [[ ! -v RMG_CLI ]] && ! $cached; then
    # Search executables only. Never guess between installations, use a command
    # from the checkout, or send shell metacharacters through a Windows .cmd.
    while IFS= read -r candidate; do
        if [[ $candidate == *.cmd ]]; then
            candidate=${candidate%.cmd}.sh
            [[ -f $candidate ]] || missing 'Windows 安装缺少 Git Bash 入口 commands/rmg.sh。'
        fi
        [[ $candidate == /* ]] || fail 'PATH 含相对路径的 rmg，已停止。'
        physical=$candidate
        if [[ -L $physical ]]; then
            physical=$(/usr/bin/readlink -f -- "$physical") || fail '无法核对 rmg 的位置。'
        fi
        parent=$(CDPATH='' cd -P -- "${physical%/*}" && pwd -P) || fail '无法核对 rmg 的目录。'
        outside_project "$parent" 'PATH 指向项目内的 rmg，已停止。'
        [[ -z $cli || $candidate -ef $cli ]] || fail 'PATH 中存在多个 rmg 入口，已停止。'
        cli=$candidate
    done < <(
        type -aP rmg 2> /dev/null || :
        # MSYS does not classify batch files as executables. Locate the sibling
        # shell entry explicitly, including the old-installation case.
        if [[ $OSTYPE == @(msys|cygwin)* ]]; then
            IFS=: read -r -a dirs <<< "$PATH"
            for dir in "${dirs[@]}"; do
                if [[ -f ${dir:-.}/rmg.cmd ]]; then printf '%s\n' "${dir:-.}/rmg.cmd"; fi
            done
        fi
    )
fi
[[ -n $cli ]] || missing '找不到本机 rmg。'
[[ $cli == /* || ($OSTYPE == @(msys|cygwin)* && $cli == [A-Za-z]:/*) ]] || fail 'RMG_CLI 必须是绝对路径。'
case ${cli,,} in *.cmd | *.bat | *.ps1) fail '请使用 Git Bash 的 commands/rmg.sh 或 rmg.exe。' ;; esac
[[ -f $cli && -x $cli ]] || fail '所选入口不存在或无法执行。'
[[ ! $cli -ef ${BASH_SOURCE[0]} ]] || fail 'RMG_CLI 指向项目脚本本身，请选择本机安装的入口。'

# Check identity and version without consuming stdin or forwarding the user's
# arguments. A preview build at the same numeric version needs an exact match.
version=$("$cli" --version < /dev/null 2> /dev/null) || fail '无法确认所选程序的版本。'
version=${version%$'\r'}
if $cached; then
    [[ $version == "remote-mng $minimum" ]] || fail '缓存版本与项目版本不一致。'
    if $prepare; then
        printf '%s\n' "$version"
        exit 0
    fi
fi
pattern='^remote-mng ([0-9]{1,9})\.([0-9]{1,9})\.([0-9]{1,9})([-+][a-zA-Z0-9.-]+)?$'
[[ $version =~ $pattern ]] || fail '所选程序未返回有效的 remote-mng 版本。'
actual=("${BASH_REMATCH[@]}")
[[ "remote-mng $minimum" =~ $pattern ]] || fail '项目 Skill 缺少有效的版本要求，请核对安装。'
for i in 1 2 3; do
    if ((10#${actual[i]} < 10#${BASH_REMATCH[i]})); then
        if [[ -v RMG_CLI ]]; then fail "$version 版本过旧。"; fi
        missing "$version 版本过旧。"
    fi
    if ((10#${actual[i]} > 10#${BASH_REMATCH[i]})); then exec "$cli" "$@"; fi
done
[[ ${actual[4]} != -* || $version == "remote-mng $minimum" ]] || fail "$version 与项目要求不一致。"
exec "$cli" "$@"

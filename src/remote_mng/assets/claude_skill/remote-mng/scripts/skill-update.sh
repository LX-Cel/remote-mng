#!/usr/bin/env bash
# Portable Skill maintenance. Never start rmg or execute files in a candidate.
set -euo pipefail
umask 077
# Git Bash without a locale can mistake UTF-8 path bytes for control characters.
if [[ $OSTYPE == @(msys|cygwin)* ]]; then export LC_ALL=C.UTF-8; fi
unset CDPATH PYTHONPATH PYTHONHOME
export MSYS2_ARG_CONV_EXCL='*'
fail() {
    printf 'remote-mng Skill: %s\n' "$1" >&2
    exit 2
}
usage() {
    printf '%s\n' 'skill-update.sh status | history' \
        'skill-update.sh check [--version X.Y.Z | --offline ABSOLUTE_SKILL_ZIP SHA256 | --backup SHA256]' \
        'skill-update.sh update CURRENT_MANIFEST_SHA256 PLAN_SHA256' \
        'skill-update.sh rollback CURRENT_MANIFEST_SHA256 BACKUP_OR_PLAN_SHA256'
}
sha() {
    local sum
    sum=$(/usr/bin/sha256sum) || exit 2
    printf '%s' "${sum:0:64}"
}
digest() { sha < "$1"; }
is_hash() { [[ $1 =~ ^[0-9a-f]{64}$ ]]; }
valid_version() { [[ $1 =~ ^(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})$ ]]; }
newer() {
    local a b c x y z
    IFS=. read -r a b c <<< "$1"
    IFS=. read -r x y z <<< "$2"
    ((a > x || (a == x && (b > y || (b == y && c > z)))))
}
no_links() {
    local p=$1
    while [[ -n $p ]]; do
        [[ ! -L $p ]] || fail '目录包含链接，未进行任何替换。'
        p=${p%/*}
    done
}
trusted_script() {
    [[ -f $1 && ! -L $1 && $(digest "$1") == "$2" ]] ||
        fail '维护脚本已变化或缺失，请先核对项目中的独立 Skill。'
}
files() {
    trusted_script "$helper" '{{RMG_FILES_SHA256}}'
    /usr/bin/bash "$helper" "$@"
}
release() {
    trusted_script "$scripts/skill-release.sh" '{{RMG_RELEASE_SHA256}}'
    /usr/bin/bash "$scripts/skill-release.sh" "$@"
}
check_current() {
    local seen
    seen=$(files verify "$target") || fail '当前 Skill 不完整或有本地修改，请保留改动并先核对 Git 差异。'
    [[ $seen == "$current" && $(digest "$target/$manifest") == "$from" ]] ||
        fail '检查后 Skill 已变化，请重新检查。'
}
# Only delete a scratch tree we created. Preserve a displaced user directory
# if the previous version cannot be restored, even after a signal.
cleanup() {
    local code=$?
    trap - EXIT
    trap '' INT TERM HUP
    set +e
    if [[ -n $swap && $swap == "$skills"/.remote-mng-swap.???????? && -d $swap && ! -L $swap ]]; then
        if [[ -d $swap/previous && ! -e $target && ! -L $target ]]; then
            /usr/bin/mv -nT -- "$swap/previous" "$target"
        fi
        if [[ -e $swap/previous || -L $swap/previous ]]; then
            printf '保留原目录，请先恢复或核对 %s/previous，禁止重复替换。\n' "$swap" >&2
            code=2
        elif [[ -e $swap/unverified || -L $swap/unverified ]]; then
            printf '已保留校验失败的副本，请核对 %s/unverified。\n' "$swap" >&2
            code=2
        else
            /usr/bin/rm -rf -- "$swap"
        fi
    fi
    if [[ -n $work && $work == "$store"/.work.???????? && -d $work && ! -L $work ]]; then
        /usr/bin/rm -rf -- "$work"
    fi
    if [[ -n $owner && -f $lock && ! -s $lock && ! -L $lock &&
        $(/usr/bin/stat -c '%d:%i:%w' -- "$lock") == "$owner" ]]; then
        /usr/bin/rm -- "$lock"
    fi
    exit "$code"
}
init_work() {
    /usr/bin/mkdir -p -- "$store/plans" "$store/backups"
    no_links "$store/plans"
    no_links "$store/backups"
    work=$(/usr/bin/mktemp -d -- "$store/.work.XXXXXXXX")
    /usr/bin/cp -- "$helper" "$work/skill-files.sh"
    helper=$work/skill-files.sh
}
keep_archive() {
    local archive=$1 saved=$2 expected=$3
    if [[ ! -e $saved && ! -L $saved ]]; then /usr/bin/mv -nT -- "$archive" "$saved"; fi
    [[ -f $saved && ! -L $saved && $(digest "$saved") == "$expected" ]] ||
        fail '本地缓存已变化，已停止以保留原文件。'
}
# Report names only; changelog text and candidate source are untrusted data.
changes() {
    local old=$1 new=$2 path name
    while IFS= read -r -d '' path; do
        name=${path#"$old/"}
        [[ $name != "$manifest" ]] || continue
        if [[ ! -f $new/$name ]]; then
            printf 'removed=%q\n' "$name"
        elif ! /usr/bin/cmp -s -- "$path" "$new/$name"; then printf 'changed=%q\n' "$name"; fi
    done < <(/usr/bin/find "$old" -type f -print0)
    while IFS= read -r -d '' path; do
        name=${path#"$new/"}
        if [[ ! -f $old/$name ]]; then printf 'added=%q\n' "$name"; fi
    done < <(/usr/bin/find "$new" -type f -print0)
}
backup_path() {
    is_hash "$1" || fail '需要历史副本的 SHA-256。'
    local items=("$store/backups/"*-"$1.zip")
    if ((${#items[@]} != 1)) || [[ ! -f ${items[0]} || -L ${items[0]} ]]; then
        fail '无法唯一识别历史副本。'
    fi
    printf '%s' "${items[0]}"
}
check() {
    local requested=latest expected='' size='' version='' archive='' result='' explicit=false
    if (($# == 2)) && [[ $1 == --backup ]]; then
        expected=$2
        archive=$(backup_path "$expected")
        printf 'source=backup\n'
    elif (($# == 3)) && [[ $1 == --offline ]]; then
        explicit=true
        archive=$2
        if [[ $OSTYPE == @(msys|cygwin)* && $archive == [a-zA-Z]:[\\/]* ]]; then
            archive=$(/usr/bin/cygpath -u "$archive")
        fi
        expected=${3,,}
        if [[ $archive != /* || $archive == //* || ! -f $archive || -L $archive ]] || ! is_hash "$expected"; then
            fail '需要本机 Skill ZIP 绝对路径及可信 SHA-256。'
        fi
        [[ $(/usr/bin/stat -c %s -- "$archive") -le 16777216 ]] || fail 'Skill ZIP 超出大小限制。'
        printf 'source=offline\n'
    else
        if (($# == 2)) && [[ $1 == --version ]]; then
            requested=$2
            explicit=true
            valid_version "$requested" || fail '指定版本应为 X.Y.Z。'
        elif (($# != 0)); then
            usage >&2
            exit 2
        fi
        result=$(release check "$requested") || exit 2
        IFS=$'\t' read -r version expected size <<< "$result"
        if ! valid_version "$version" || ! is_hash "$expected" ||
            [[ ! $size =~ ^[1-9][0-9]{0,7}$ || $size -gt 16777216 ]]; then
            fail '无效的发行信息。'
        fi
        [[ $requested == latest || $requested == "$version" ]] || fail '返回的发行版本与要求不符。'
        if [[ -n ${RMG_SKILL_MIRROR-} ]]; then
            printf 'source=mirror\n'
        else printf 'source=github\nnotes=https://github.com/LX-Cel/remote-mng/releases/tag/v%s\n' "$version"; fi
        if [[ $version == "$current" ]]; then
            printf 'state=unchanged\n'
            return
        fi
        if ! $explicit && ! newer "$version" "$current"; then
            printf 'state=local_newer\n'
            return
        fi
    fi
    init_work
    if [[ -n $archive ]]; then
        /usr/bin/cp -- "$archive" "$work/candidate.zip"
    else
        release fetch "$version" "$expected" "$work/candidate.zip"
        [[ $(/usr/bin/stat -c %s -- "$work/candidate.zip") == "$size" ]] || fail '发行包大小不符。'
    fi
    [[ $(digest "$work/candidate.zip") == "$expected" ]] || fail 'Skill ZIP 的 SHA-256 不一致。'
    local candidate action
    candidate=$(files unpack "$work/candidate.zip" "$work/preview") || fail '无法验证候选 Skill。'
    if ! valid_version "$candidate" || [[ -n $version && $version != "$candidate" ]]; then
        fail '版本不符。'
    fi
    check_current
    if [[ $candidate == "$current" ]]; then
        [[ $(digest "$work/preview/$manifest") == "$from" ]] || fail '同一版本的内容不同，请核对发行来源。'
        printf 'state=unchanged\n'
        return
    fi
    if newer "$candidate" "$current"; then action=update; else action=rollback; fi
    changes "$target" "$work/preview"
    keep_archive "$work/candidate.zip" "$store/plans/$from-$expected.zip" "$expected"
    printf 'state=review\naction=%s\ncandidate=%s\nplan=%s\n' "$action" "$candidate" "$expected"
}
history() {
    local item name id version
    for item in "$store/backups/"*.zip; do
        [[ -f $item && ! -L $item ]] || continue
        name=${item##*/}
        version=${name%%-*}
        id=${name#*-}
        id=${id%.zip}
        if valid_version "$version" && is_hash "$id" && [[ $(digest "$item") == "$id" ]]; then
            printf 'backup=%s %s\n' "$version" "$id"
        else printf 'warning=unverified_backup\n'; fi
    done
}
replace_skill() {
    local action=$1 id=$3 archive="$store/plans/$from-$3.zip" candidate saved version new_hash
    if ! is_hash "$2" || ! is_hash "$id" || [[ $2 != "$from" ]]; then
        fail '当前 Skill 与核对记录不符，请重新检查。'
    fi
    if [[ $action == rollback && ! -e $archive ]]; then
        archive=$(backup_path "$id")
    fi
    [[ -f $archive && ! -L $archive ]] || fail '找不到本项目的计划或备份，请重新检查。'
    init_work
    /usr/bin/cp -- "$archive" "$work/requested.zip"
    [[ $(digest "$work/requested.zip") == "$id" ]] || fail '计划或备份校验失败。'
    # The CLI's SoftFileLock respects an empty marker. Non-protocol text
    # could be reclaimed as malformed during a longer update.
    if [[ -e $lock || -L $lock ]] || ! (
        set -C
        : > "$lock"
    ) 2> /dev/null; then
        fail '项目正在变更或有遗留锁，请先核对。'
    fi
    owner=$(/usr/bin/stat -c '%d:%i:%w' -- "$lock")
    check_current
    swap=$(/usr/bin/mktemp -d -- "$skills/.remote-mng-swap.XXXXXXXX")
    candidate=$(files unpack "$work/requested.zip" "$swap/candidate") || fail '候选版本已损坏。'
    valid_version "$candidate" || fail '版本格式不符。'
    if [[ $action == update ]]; then
        newer "$candidate" "$current" || fail '请使用 rollback 回退到较早版本。'
    else newer "$current" "$candidate" || fail '回退目标应早于当前版本。'; fi
    new_hash=$(digest "$swap/candidate/$manifest")
    version=$(files pack "$target" "$work/previous.zip") || fail '未能建立原版本备份。'
    [[ $version == "$current" ]] || fail '备份版本与当前版本不符。'
    version=$(files unpack "$work/previous.zip" "$work/restored") || fail '无法验证本地备份。'
    [[ $version == "$current" && $(digest "$work/restored/$manifest") == "$from" ]] || fail '备份内容有变化。'
    saved=$(digest "$work/previous.zip")
    keep_archive "$work/previous.zip" "$store/backups/$current-$saved.zip" "$saved"
    check_current
    cd -- "$skills"
    /usr/bin/mv -nT -- "$target" "$swap/previous"
    [[ ! -e $target && -d $swap/previous ]] || fail '原目录繁忙，未替换。'
    /usr/bin/mv -nT -- "$swap/candidate" "$target"
    if [[ -e $swap/candidate ]] || ! version=$(files verify "$target") ||
        [[ $version != "$candidate" || $(digest "$target/$manifest") != "$new_hash" ]]; then
        if [[ ! -e $swap/candidate && -d $target && ! -L $target ]]; then
            /usr/bin/mv -nT -- "$target" "$swap/unverified"
        fi
        fail '切换校验失败，将尝试恢复原目录。'
    fi
    # Detect edits made through another open handle during the swap.
    [[ $(files verify "$swap/previous") == "$current" && $(digest "$swap/previous/$manifest") == "$from" ]] ||
        fail '原目录在切换期间被修改，已保留两个副本，请核对。'
    [[ $swap == "$skills"/.remote-mng-swap.???????? && -d $swap && ! -L $swap ]] || fail '临时目录有变化。'
    /usr/bin/mv -nT -- "$swap/previous" "$swap/discarded"
    printf 'state=completed\ninstalled=%s\ninstalled_manifest=%s\nbackup=%s\n' "$candidate" "$new_hash" "$saved"
}
main() {
    local command=${1:-status}
    if (($#)); then shift; fi
    if [[ $command == --help || $command == -h ]]; then
        usage
        return
    fi
    scripts=$(CDPATH='' cd -L -- "${BASH_SOURCE[0]%/*}" && pwd -L)
    no_links "$scripts"
    target=${scripts%/*}
    skills=${target%/*}
    manifest=.remote-mng-install.json
    [[ $target == */skills/remote-mng ]] || fail '仅支持已安装在 skills/remote-mng 下的独立 Skill。'
    helper=$scripts/skill-files.sh
    current=$(files verify "$target") || fail '当前 Skill 未通过校验，个人绑定版或有修改的副本不能自动替换。'
    valid_version "$current" || fail '版本格式不符。'
    from=$(digest "$target/$manifest")
    printf 'current=%s\nmanifest=%s\n' "$current" "$from"
    local profile=${CLAUDE_CONFIG_DIR:-$HOME/.claude} storage project part key
    if [[ $OSTYPE == @(msys|cygwin)* ]]; then
        profile=$(/usr/bin/cygpath -au "$profile")
        storage=${RMG_SKILL_HOME:-${LOCALAPPDATA:-$HOME}/remote-mng-skill}
        [[ $storage == /* || $storage == [a-zA-Z]:[\\/]* ]] || fail '缓存目录须为绝对路径。'
        storage=$(/usr/bin/cygpath -au "$storage")
    else storage=${RMG_SKILL_HOME:-$HOME/.local/share/remote-mng-skill}; fi
    if [[ -e $profile/skills/remote-mng && ! $profile/skills/remote-mng -ef $target ]]; then
        printf 'warning=personal_skill_also_present\n'
    fi
    [[ $storage == /* && $storage != //* && $storage != / && /$storage/ != */../* ]] || fail '缓存目录须为本机绝对路径。'
    project=$target
    if [[ $target == */.claude/skills/remote-mng ]]; then
        local root=${target%/.claude/skills/remote-mng}
        if [[ -n $root && ! $root -ef $HOME ]]; then project=$root; fi
    fi
    key=$(printf '%s' "$target" | sha)
    store=$storage/skill-updates/$key
    no_links "$store/backups"
    no_links "$store/plans"
    part=$store
    while [[ -n $part ]]; do
        [[ ! $part -ef $project ]] || fail '备份目录必须在项目之外。'
        part=${part%/*}
    done
    lock=$skills/.remote-mng-project.lock
    work=''
    swap=''
    owner=''
    trap cleanup EXIT
    trap 'exit 2' INT TERM HUP
    case $command in
        status)
            (($# == 0)) || fail 'status 不接受参数。'
            printf 'state=verified\n'
            ;;
        history)
            (($# == 0)) || fail 'history 不接受参数。'
            history
            ;;
        check) check "$@" ;;
        update | rollback)
            (($# == 2)) || fail '需要当前清单摘要和计划或备份摘要。'
            replace_skill "$command" "$@"
            ;;
        *)
            usage >&2
            exit 2
            ;;
    esac
}
if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    # Close the script before replacing its directory. Windows filesystems can
    # deny renames while Bash holds it open, including on WSL mounted drives.
    if [[ ${1-} == update || ${1-} == rollback ]]; then
        exec /usr/bin/bash --noprofile --norc -c 'source "$1"; shift; main "$@"' skill-maintenance "$0" "$@"
    fi
    main "$@"
fi

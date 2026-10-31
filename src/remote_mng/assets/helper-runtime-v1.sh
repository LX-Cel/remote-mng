# Shared bootstrap for restricted BusyBox builds with missing PATH applet links.
# Never changes PATH, creates links, elevates privileges, or enters a debug shell.
rmg_busybox_has() {
    case "
$RMG_BUSYBOX_APPLETS
" in *"
$1
"*) return 0;; *) return 1;; esac
}
rmg_set_tool() {
    # Fixed names and individually pinned paths: no eval, no shared executable
    # variable that could silently redirect a previously selected applet.
    case "$1" in
        sh) RMG_NATIVE_SH=; RMG_SH_BOX=$2; sh() { "$RMG_SH_BOX" sh "$@"; };;
        setsid) RMG_NATIVE_SETSID=; RMG_SETSID_BOX=$2; setsid() { "$RMG_SETSID_BOX" setsid "$@"; };;
        cat) RMG_CAT_BOX=$2; cat() { "$RMG_CAT_BOX" cat "$@"; };;
        mkdir) RMG_MKDIR_BOX=$2; mkdir() { "$RMG_MKDIR_BOX" mkdir "$@"; };;
        mv) RMG_MV_BOX=$2; mv() { "$RMG_MV_BOX" mv "$@"; };;
        chmod) RMG_CHMOD_BOX=$2; chmod() { "$RMG_CHMOD_BOX" chmod "$@"; };;
        date) RMG_DATE_BOX=$2; date() { "$RMG_DATE_BOX" date "$@"; };;
        sleep) RMG_SLEEP_BOX=$2; sleep() { "$RMG_SLEEP_BOX" sleep "$@"; };;
        tail) RMG_TAIL_BOX=$2; tail() { "$RMG_TAIL_BOX" tail "$@"; };;
        head) RMG_HEAD_BOX=$2; head() { "$RMG_HEAD_BOX" head "$@"; };;
        wc) RMG_WC_BOX=$2; wc() { "$RMG_WC_BOX" wc "$@"; };;
        base64) RMG_BASE64_BOX=$2; base64() { "$RMG_BASE64_BOX" base64 "$@"; };;
        tr) RMG_TR_BOX=$2; tr() { "$RMG_TR_BOX" tr "$@"; };;
        dd) RMG_DD_BOX=$2; dd() { "$RMG_DD_BOX" dd "$@"; };;
        mkfifo) RMG_MKFIFO_BOX=$2; mkfifo() { "$RMG_MKFIFO_BOX" mkfifo "$@"; };;
        rm) RMG_RM_BOX=$2; rm() { "$RMG_RM_BOX" rm "$@"; };;
        df) RMG_DF_BOX=$2; df() { "$RMG_DF_BOX" df "$@"; };;
        du) RMG_DU_BOX=$2; du() { "$RMG_DU_BOX" du "$@"; };;
        awk) RMG_AWK_BOX=$2; awk() { "$RMG_AWK_BOX" awk "$@"; };;
        id) RMG_ID_BOX=$2; id() { "$RMG_ID_BOX" id "$@"; };;
        stat) RMG_STAT_BOX=$2; stat() { "$RMG_STAT_BOX" stat "$@"; };;
        rmdir) RMG_RMDIR_BOX=$2; rmdir() { "$RMG_RMDIR_BOX" rmdir "$@"; };;
        *) return 1;;
    esac
}
rmg_fallback_tool() {
    rmg_fallback_name=$1
    rmg_path_box=$(command -v busybox 2>/dev/null) || rmg_path_box=
    for rmg_candidate in "$rmg_path_box" /bin/busybox /usr/bin/busybox /sbin/busybox /usr/sbin/busybox /opt/debug/busybox; do
        [ -n "$rmg_candidate" ] && [ -f "$rmg_candidate" ] && [ -x "$rmg_candidate" ] || continue
        rmg_applets=$("$rmg_candidate" --list 2>/dev/null) || continue
        case "
$rmg_applets
" in *"
$rmg_fallback_name
"*) :;; *) continue;; esac
        rmg_set_tool "$rmg_fallback_name" "$rmg_candidate" || return 1
        # The helper supplies this fixed callback; listing an applet does not
        # prove that byte offsets and optional BusyBox features were built in.
        if verify_tool_operation "$rmg_fallback_name"; then
            RMG_BUSYBOX=$rmg_candidate
            RMG_RUNTIME_MODE=busybox_fallback
            return 0
        fi
    done
    return 1
}
rmg_runtime_setup() {
    RMG_NATIVE_SH=$(command -v sh 2>/dev/null) || RMG_NATIVE_SH=
    RMG_NATIVE_SETSID=$(command -v setsid 2>/dev/null) || RMG_NATIVE_SETSID=
    RMG_BUSYBOX=
    RMG_BUSYBOX_APPLETS=
    RMG_RUNTIME_MODE=native
    rmg_missing=
    for rmg_item in sh setsid cat mkdir mv chmod date sleep tail head wc base64 tr dd mkfifo rm df du awk; do
        command -v "$rmg_item" >/dev/null 2>&1 || rmg_missing="$rmg_missing $rmg_item"
    done
    # Standalone BusyBox ash exposes applets as builtins: command -v returns
    # "sh", not a filesystem path. Still identify that BusyBox runtime.
    case "$RMG_NATIVE_SH" in /*) [ -n "$rmg_missing" ] || return 0;; esac
    rmg_wanted=$rmg_missing
    [ -n "$rmg_wanted" ] || rmg_wanted=' sh'
    rmg_path_box=$(command -v busybox 2>/dev/null) || rmg_path_box=
    rmg_best=0
    for rmg_candidate in "$rmg_path_box" /bin/busybox /usr/bin/busybox /sbin/busybox /usr/sbin/busybox /opt/debug/busybox; do
        [ -n "$rmg_candidate" ] && [ -f "$rmg_candidate" ] && [ -x "$rmg_candidate" ] || continue
        rmg_applets=$("$rmg_candidate" --list 2>/dev/null) || continue
        rmg_score=0
        for rmg_item in $rmg_wanted; do
            case "
$rmg_applets
" in *"
$rmg_item
"*) rmg_score=$((rmg_score + 1));; esac
        done
        if [ "$rmg_score" -gt "$rmg_best" ]; then
            RMG_BUSYBOX=$rmg_candidate
            RMG_BUSYBOX_APPLETS=$rmg_applets
            rmg_best=$rmg_score
        fi
    done
    [ -n "$RMG_BUSYBOX" ] || return 0
    RMG_RUNTIME_MODE=busybox_fallback
    # ash standalone applets may be virtual builtins, not executable PATH
    # entries. setsid ultimately execs its argv, so pin those to the verified
    # absolute BusyBox binary instead of passing a bare "sh" or "setsid".
    case "$RMG_NATIVE_SH" in /*) :;; *) rmg_busybox_has sh && rmg_set_tool sh "$RMG_BUSYBOX";; esac
    case "$RMG_NATIVE_SETSID" in /*) :;; *) rmg_busybox_has setsid && rmg_set_tool setsid "$RMG_BUSYBOX";; esac
    for rmg_item in $rmg_missing; do
        rmg_busybox_has "$rmg_item" || continue
        RMG_RUNTIME_MODE=busybox_fallback
        rmg_set_tool "$rmg_item" "$RMG_BUSYBOX"
    done
}
rmg_has_tool() { command -v "$1" >/dev/null 2>&1; }
rmg_optional_tool() {
    # Diagnostics may use extra applets; existing job execution never requires
    # them. Only fixed names can create shell functions, and no links are made.
    case "$1" in id|stat|rmdir) :;; *) return 1;; esac
    command -v "$1" >/dev/null 2>&1 && return 0
    rmg_optional_name=$1
    rmg_optional_path=$(command -v busybox 2>/dev/null) || rmg_optional_path=
    for rmg_optional_box in "$RMG_BUSYBOX" "$rmg_optional_path" /bin/busybox /usr/bin/busybox /sbin/busybox /usr/sbin/busybox /opt/debug/busybox; do
        test -n "$rmg_optional_box" && test -f "$rmg_optional_box" && test -x "$rmg_optional_box" || continue
        rmg_optional_applets=$("$rmg_optional_box" --list 2>/dev/null) || continue
        case "
$rmg_optional_applets
" in *"
$rmg_optional_name
"*) rmg_set_tool "$rmg_optional_name" "$rmg_optional_box"; return $?;; esac
    done
    return 1
}
rmg_shell() {
    if [ -n "$RMG_NATIVE_SH" ]; then "$RMG_NATIVE_SH" "$@"
    elif [ -n "${RMG_SH_BOX-}" ]; then "$RMG_SH_BOX" sh "$@"
    else printf 'error\tmissing_dependency\nmessage\tsh\n'; return 1; fi
}
# Called only in the detached launcher subshell. exec preserves process identity.
rmg_detach() {
    if [ -n "$RMG_NATIVE_SETSID" ]; then
        if [ -n "$RMG_NATIVE_SH" ]; then exec "$RMG_NATIVE_SETSID" "$RMG_NATIVE_SH" "$@"
        else exec "$RMG_NATIVE_SETSID" "$RMG_SH_BOX" sh "$@"; fi
    elif [ -n "$RMG_NATIVE_SH" ]; then exec "$RMG_SETSID_BOX" setsid "$RMG_NATIVE_SH" "$@"
    else exec "$RMG_SETSID_BOX" setsid "$RMG_SH_BOX" sh "$@"; fi
}
rmg_runtime_setup


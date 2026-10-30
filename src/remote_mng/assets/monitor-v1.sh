# Read-only, bounded sampling. Runs in a separate command connection, never a TI frontend.
LC_ALL=C
export LC_ALL
_rmg_bb=''
for _rmg_candidate in "$(command -v busybox 2>/dev/null)" /bin/busybox /usr/bin/busybox /sbin/busybox /usr/sbin/busybox /opt/debug/busybox; do
    if test -n "$_rmg_candidate" && "$_rmg_candidate" --list >/dev/null 2>&1; then _rmg_bb=$_rmg_candidate; break; fi
done
rmg_tool() {
    _rmg_name=$1; shift
    if command -v "$_rmg_name" >/dev/null 2>&1; then
        "$_rmg_name" "$@" && return 0
    fi
    test -n "$_rmg_bb" || return 127
    "$_rmg_bb" "$_rmg_name" "$@"
}
# Validate framing and byte limiting before using them on device output.
test "$(printf abc | rmg_tool head -c 2 2>/dev/null)" = ab || exit 125
test "$(printf abc | rmg_tool base64 2>/dev/null)" = YWJj || exit 125
rmg_emit() {
    printf '\nRMG_MON_1\t%s\t' "$1"
    printf '%s' "$2" | rmg_tool base64 | rmg_tool tr -d '\r\n'
    printf '\n'
}
rmg_read() { rmg_tool head -c "$2" "$1" 2>/dev/null; }
rmg_emit nonce "$RMG_MON_NONCE"
rmg_emit boot_id "$(rmg_read /proc/sys/kernel/random/boot_id 128)"
rmg_emit uptime "$(rmg_read /proc/uptime 128)"
rmg_emit load "$(rmg_read /proc/loadavg 128)"
rmg_emit memory "$(rmg_read /proc/meminfo 4096)"
rmg_emit cpu "$(rmg_read /proc/stat 8192)"
rmg_emit hostname "$(rmg_read /proc/sys/kernel/hostname 256)"
rmg_emit remote_time "$(rmg_tool date +%s 2>/dev/null)"
rmg_emit collector_tty "$(rmg_tool tty 2>/dev/null)"
_rmg_df=$(rmg_tool df -Pk / 2>/dev/null) || _rmg_df=$(rmg_tool df -k / 2>/dev/null) || _rmg_df=''
rmg_emit disk "$_rmg_df"
# utmp is a source of login records, never a census of real people.
_rmg_who=$(rmg_tool who 2>/dev/null); _rmg_who_rc=$?
if test "$_rmg_who_rc" = 0; then
    rmg_emit sessions_source who
    rmg_emit sessions "$(printf '%s' "$_rmg_who" | rmg_tool head -c 16384)"
else
    rmg_emit sessions_source unavailable
fi
rmg_file() {
    _rmg_idx=$1; _rmg_path=$2
    if ! test -f "$_rmg_path" || ! test -r "$_rmg_path"; then rmg_emit "file_$_rmg_idx" unavailable; return; fi
    _rmg_before=$(rmg_tool stat -c '%s:%Y:%d:%i' "$_rmg_path" 2>/dev/null) || { rmg_emit "file_$_rmg_idx" unavailable; return; }
    if test "${_rmg_before%%:*}" -gt 16777216 2>/dev/null; then rmg_emit "file_$_rmg_idx" unavailable; return; fi
    # BusyBox builds commonly omit cksum but include sha256sum. Limit both reads.
    _rmg_digest=$(rmg_tool head -c 16777217 "$_rmg_path" 2>/dev/null | rmg_tool sha256sum 2>/dev/null)
    if test "$?" = 0; then
        set -- $_rmg_digest
        _rmg_sum="$1 $(rmg_tool head -c 16777217 "$_rmg_path" 2>/dev/null | rmg_tool wc -c)"
    else
        _rmg_sum=$(rmg_tool head -c 16777217 "$_rmg_path" 2>/dev/null | rmg_tool cksum 2>/dev/null)
    fi
    _rmg_after=$(rmg_tool stat -c '%s:%Y:%d:%i' "$_rmg_path" 2>/dev/null)
    set -- $_rmg_sum
    if test "$_rmg_before" != "$_rmg_after" || test "$#" != 2 || test "$2" != "${_rmg_before%%:*}"; then
        rmg_emit "file_$_rmg_idx" unavailable; return
    fi
    rmg_emit "file_$_rmg_idx" "$_rmg_sum"
}
rmg_log() {
    _rmg_idx=$1; _rmg_path=$2; _rmg_old=$3; _rmg_offset=$4
    if ! test -f "$_rmg_path" || ! test -r "$_rmg_path"; then rmg_emit "log_status_$_rmg_idx" unavailable; return; fi
    test "$((2147483647 + 1))" = 2147483648 || { rmg_emit "log_status_$_rmg_idx" unsupported; return; }
    _rmg_meta=$(rmg_tool stat -c '%d:%i:%s' "$_rmg_path" 2>/dev/null) || { rmg_emit "log_status_$_rmg_idx" unsupported; return; }
    _rmg_id=${_rmg_meta%:*}; _rmg_end=${_rmg_meta##*:}
    case $_rmg_end in ''|*[!0-9]*) rmg_emit "log_status_$_rmg_idx" unsupported; return;; esac
    _rmg_start=$_rmg_offset; _rmg_gap=0
    if test "$_rmg_id" != "$_rmg_old" || test "$_rmg_start" -gt "$_rmg_end"; then _rmg_start=0; _rmg_gap=1; fi
    if test "$((_rmg_end - _rmg_start))" -gt 8192; then _rmg_start=$((_rmg_end - 8192)); _rmg_gap=1; fi
    _rmg_count=$((_rmg_end - _rmg_start))
    # Base64 is applied before command substitution to retain trailing newlines.
    _rmg_data=$(rmg_tool dd if="$_rmg_path" bs=1 skip="$_rmg_start" count="$_rmg_count" 2>/dev/null | rmg_tool base64 2>/dev/null)
    _rmg_after=$(rmg_tool stat -c '%d:%i:%s' "$_rmg_path" 2>/dev/null)
    if test "${_rmg_after%:*}" != "$_rmg_id" || test "${_rmg_after##*:}" -lt "$_rmg_end" 2>/dev/null; then
        rmg_emit "log_status_$_rmg_idx" changed_during_read; return
    fi
    rmg_emit "log_status_$_rmg_idx" ok
    rmg_emit "log_meta_$_rmg_idx" "$_rmg_id|$_rmg_start|$_rmg_end|$_rmg_gap"
    rmg_emit "log_data_$_rmg_idx" "$_rmg_data"
}
# Configured file/log calls are appended as individually shell-quoted arguments.

"""Same-connection identity and bounded, private Helper storage probes."""
from __future__ import annotations

import re
import shlex
import time
import uuid

from .errors import RemoteError


# Optional tools are used for diagnostics and installation validation only. They
# must not become prerequisites for querying existing jobs on older firmware.
SUPPORT = r'''
rmg_storage_identity() {
    rmg_storage_uid=; rmg_storage_user=
    rmg_optional_tool id >/dev/null 2>&1 || :
    rmg_optional_tool stat >/dev/null 2>&1 || :
    rmg_optional_tool rmdir >/dev/null 2>&1 || :
    if command -v id >/dev/null 2>&1; then
        rmg_storage_uid=$(id -u 2>/dev/null) || rmg_storage_uid=
        rmg_storage_user=$(id -un 2>/dev/null) || rmg_storage_user=
    fi
    case "$rmg_storage_uid" in ''|*[!0-9]*)
        rmg_storage_uid=
        if test -r /proc/self/status; then
            while read -r rmg_key rmg_real rmg_effective rmg_rest; do
                if test "$rmg_key" = Uid:; then rmg_storage_uid=$rmg_effective; break; fi
            done < /proc/self/status
        fi;;
    esac
    case "$rmg_storage_uid" in ''|*[!0-9]*) rmg_storage_uid=;; esac
    if test -z "$rmg_storage_user" && test -n "$rmg_storage_uid" && test -r /etc/passwd; then
        while IFS=: read -r rmg_name rmg_pass rmg_uid rmg_rest; do
            if test "$rmg_uid" = "$rmg_storage_uid"; then rmg_storage_user=$rmg_name; break; fi
        done < /etc/passwd
    fi
}
rmg_storage_emit_identity() {
    printf 'execution_uid\t%s\nexecution_username\t%s\nexecution_home\t%s\n' \
        "$rmg_storage_uid" "$rmg_storage_user" "${HOME-}"
}
rmg_storage_phase() {
    rmg_install_phase=$1
    printf 'install_phase\t%s\n' "$rmg_install_phase"
}
rmg_storage_error_reason() {
    case "$1" in
        *'Read-only file system'*) rmg_storage_reason=read_only_filesystem;;
        *'No space left on device'*|*'Disk quota exceeded'*) rmg_storage_reason=insufficient_space;;
        *'Permission denied'*|*'Operation not permitted'*) rmg_storage_reason=permission_denied;;
        *'Not a directory'*|*'File exists'*|*'Is a directory'*) rmg_storage_reason=path_conflict;;
        *) rmg_storage_reason=write_probe_failed;;
    esac
}
rmg_storage_check_path() {
    rmg_storage_reason=; rmg_storage_error=
    rmg_storage_path=$1
    case "$rmg_storage_path" in
        /*) :;; *) rmg_storage_reason=home_unavailable; return 1;;
    esac
    case "/${rmg_storage_path#/}/" in
        *'/../'*|*'/./'*) rmg_storage_reason=path_conflict; return 1;;
    esac
    rmg_storage_cursor=$rmg_storage_path
    while :; do
        if test -L "$rmg_storage_cursor"; then rmg_storage_reason=unsafe_symlink; return 1; fi
        if test -e "$rmg_storage_cursor" && ! test -d "$rmg_storage_cursor"; then
            rmg_storage_reason=path_conflict; return 1
        fi
        test "$rmg_storage_cursor" = / && break
        rmg_storage_cursor=${rmg_storage_cursor%/*}
        test -n "$rmg_storage_cursor" || rmg_storage_cursor=/
    done
    if test -z "$rmg_storage_uid" || ! command -v stat >/dev/null 2>&1; then
        rmg_storage_reason=capability_unavailable; return 1
    fi
    if test -d "$rmg_storage_path"; then
        rmg_storage_attrs=$(stat -c '%u %a' "$rmg_storage_path" 2>/dev/null) || {
            rmg_storage_reason=capability_unavailable; return 1;
        }
        set -f; set -- $rmg_storage_attrs
        if test "$#" -ne 2; then rmg_storage_reason=capability_unavailable; return 1; fi
        case "$1:$2" in *[!0-9:]*|:*|*:) rmg_storage_reason=capability_unavailable; return 1;; esac
        case "$2" in *[!0-7]*|????????*) rmg_storage_reason=capability_unavailable; return 1;; esac
        if test "$1" != "$rmg_storage_uid"; then rmg_storage_reason=unsafe_owner; return 1; fi
        if test "$((0$2 & 0022))" -ne 0; then rmg_storage_reason=unsafe_permissions; return 1; fi
    fi
    return 0
}
rmg_storage_install_guard() {
    if ! rmg_storage_check_path "$root"; then rmg_storage_install_failure "$rmg_storage_reason"; fi
    if ! rmg_storage_check_path "$root/jobs"; then rmg_storage_install_failure "$rmg_storage_reason"; fi
}
rmg_storage_emit_path_status() {
    if rmg_storage_check_path "$root"; then
        if test -d "$root"; then rmg_storage_reason=metadata_verified
        else rmg_storage_reason=not_created; fi
    fi
    printf 'directory_status\t%s\nresolved_helper_dir\t%s\n' "$rmg_storage_reason" "$root"
}
rmg_storage_install_failure() {
    rmg_storage_reason=$1
    case "$rmg_storage_reason" in
        unsafe_*) rmg_storage_code=helper_directory_unsafe;;
        path_conflict) rmg_storage_code=helper_path_conflict;;
        capability_unavailable) rmg_storage_code=helper_storage_unverified;;
        *) rmg_storage_code=helper_directory_unwritable;;
    esac
    printf 'error\t%s\nmessage\tHelper storage operation failed\nstorage_reason\t%s\ninstall_phase\t%s\n' \
        "$rmg_storage_code" "$rmg_storage_reason" "${rmg_install_phase-inspect}"
    printf 'resolved_helper_dir\t%s\n' "$root"
    test -z "$rmg_storage_error" || printf '%s\n' "$rmg_storage_error" >&2
    exit 1
}
rmg_storage_probe_cleanup() {
    if test "${rmg_storage_probe_owned-}" = yes; then
        rm -f "$rmg_storage_probe/write-check" 2>/dev/null || return 1
        rmdir "$rmg_storage_probe" 2>/dev/null || return 1
        rmg_storage_probe_owned=
    fi
}
rmg_storage_probe() {
    rmg_storage_writable=unknown
    if ! rmg_storage_probe_cleanup; then rmg_storage_reason=cleanup_failed; rmg_storage_writable=false; return; fi
    rmg_storage_probe_owned=
    rmg_storage_probe=
    if ! rmg_storage_check_path "$1"; then
        test "$rmg_storage_reason" = capability_unavailable || rmg_storage_writable=false
        return
    fi
    if test -e "$1/jobs" || test -L "$1/jobs"; then
        if ! rmg_storage_check_path "$1/jobs"; then
            test "$rmg_storage_reason" = capability_unavailable || rmg_storage_writable=false
            return
        fi
    fi
    for rmg_storage_tool in mkdir rm rmdir; do
        if ! command -v "$rmg_storage_tool" >/dev/null 2>&1; then rmg_storage_reason=capability_unavailable; return; fi
    done
    rmg_storage_parent=$1
    while ! test -d "$rmg_storage_parent"; do
        rmg_storage_parent=${rmg_storage_parent%/*}
        test -n "$rmg_storage_parent" || rmg_storage_parent=/
    done
    rmg_storage_probe="$rmg_storage_parent/.remote-mng-probe-$rmg_storage_nonce-$rmg_storage_index"
    if rmg_storage_error=$( (umask 077; mkdir "$rmg_storage_probe") 2>&1); then
        rmg_storage_probe_owned=yes
    else
        rmg_storage_error_reason "$rmg_storage_error"
        rmg_storage_writable=false
        return
    fi
    trap 'rmg_storage_probe_cleanup' 0
    trap 'exit 1' 1 2 15
    if rmg_storage_error=$( (umask 077; printf rmg > "$rmg_storage_probe/write-check") 2>&1); then
        rmg_storage_reason=writable; rmg_storage_writable=true
    else
        rmg_storage_error_reason "$rmg_storage_error"
        rmg_storage_writable=false
    fi
    if ! rmg_storage_probe_cleanup; then
        rmg_storage_reason=cleanup_failed; rmg_storage_writable=false
    fi
    trap - 1 2 15
}
rmg_storage_history() {
    rmg_storage_history_status=unknown
    rmg_storage_existing_jobs=false
    # A missing/relative HOME has no resolved old storage location. For an
    # absolute path, failed test -e alone is not proof of absence: first find
    # an observable ancestor and reject unreadable or redirected entries.
    if test -z "$1"; then rmg_storage_history_status=absent; return; fi
    rmg_history_cursor=$1
    while :; do
        test -L "$rmg_history_cursor" && return
        if test -e "$rmg_history_cursor"; then
            test -d "$rmg_history_cursor" && test -r "$rmg_history_cursor" && test -x "$rmg_history_cursor" || return
            break
        fi
        test "$rmg_history_cursor" = / && return
        rmg_history_cursor=${rmg_history_cursor%/*}
        test -n "$rmg_history_cursor" || rmg_history_cursor=/
    done
    if test "$rmg_history_cursor" != "$1"; then rmg_storage_history_status=absent; return; fi
    test -L "$1/jobs" && return
    if ! test -e "$1/jobs"; then rmg_storage_history_status=absent; return; fi
    test -d "$1/jobs" && test -r "$1/jobs" && test -x "$1/jobs" || return
    if (set +f; for rmg_history_entry in "$1/jobs/"* "$1/jobs/".[!.]* "$1/jobs/"..?*; do
        if test -e "$rmg_history_entry" || test -L "$rmg_history_entry"; then exit 0; fi
    done; exit 1); then
        rmg_storage_existing_jobs=true
        rmg_storage_history_status=present
    else
        rmg_storage_history_status=absent
    fi
}
rmg_storage_candidate() {
    rmg_storage_requested=$1; rmg_storage_resolved=$2
    rmg_storage_existing_helper=false; rmg_storage_existing_jobs=false
    if test -n "$rmg_storage_resolved"; then
        if test -e "$rmg_storage_resolved/job-helper-v1.sh" || test -L "$rmg_storage_resolved/job-helper-v1.sh"; then
            rmg_storage_existing_helper=true
        fi
    fi
    rmg_storage_history "$rmg_storage_resolved"
    rmg_storage_probe "$rmg_storage_resolved"
    case "$rmg_storage_resolved" in
        /tmp|/tmp/*|/run|/run/*|/var/run|/var/run/*|/dev/shm|/dev/shm/*) rmg_storage_persistence=volatile;;
        *) rmg_storage_persistence=unknown;;
    esac
    printf 'candidate_%s_path\t%s\ncandidate_%s_resolved_path\t%s\n' \
        "$rmg_storage_index" "$rmg_storage_requested" "$rmg_storage_index" "$rmg_storage_resolved"
    printf 'candidate_%s_writable\t%s\ncandidate_%s_reason\t%s\n' \
        "$rmg_storage_index" "$rmg_storage_writable" "$rmg_storage_index" "$rmg_storage_reason"
    printf 'candidate_%s_persistence\t%s\ncandidate_%s_existing_helper\t%s\ncandidate_%s_existing_jobs\t%s\n' \
        "$rmg_storage_index" "$rmg_storage_persistence" "$rmg_storage_index" "$rmg_storage_existing_helper" \
        "$rmg_storage_index" "$rmg_storage_existing_jobs"
    printf 'candidate_%s_history_status\t%s\n' "$rmg_storage_index" "$rmg_storage_history_status"
    if test "$rmg_storage_reason" = cleanup_failed; then
        printf 'candidate_%s_probe_path\t%s\n' "$rmg_storage_index" "$rmg_storage_probe"
    fi
    rmg_storage_index=$((rmg_storage_index + 1))
}
'''


def execution(target, parsed):
    uid = str(parsed.get("execution_uid", ""))
    return {"protocol": target.get("protocol", "ssh"),
            "configured_username": target.get("username"),
            "username": parsed.get("execution_username") or None,
            "uid": int(uid) if re.fullmatch(r"[0-9]{1,20}", uid) else None,
            "home": parsed.get("execution_home") or None}


def validate_paths(paths):
    if paths is None:
        return
    if (not isinstance(paths, list) or not 1 <= len(paths) <= 8 or
            any(not isinstance(path, str) or not path.startswith("/") or len(path) > 4096 or
                any(ord(char) < 32 or ord(char) == 127 for char in path) for path in paths)):
        raise RemoteError("invalid_helper_paths", "Choose 1 to 8 absolute storage paths without control characters")


def installation_expectation(expected_execution, expected_directory):
    """Generate a same-shell guard; callers must send it before any mutation."""
    conditions = []
    if expected_execution is not None:
        if (not isinstance(expected_execution, dict) or type(expected_execution.get("uid")) is not int or
                expected_execution["uid"] < 0 or "home" not in expected_execution or
                expected_execution["home"] is not None and
                (not isinstance(expected_execution["home"], str) or "\x00" in expected_execution["home"])):
            raise RemoteError("invalid_argument", "Expected execution identity requires an observed numeric UID and HOME")
        conditions.extend((f'test "$rmg_storage_uid" != {shlex.quote(str(expected_execution["uid"]))}',
                           f'test "${{HOME-}}" != {shlex.quote(expected_execution["home"] or "")}'))
    if expected_directory is not None:
        try:
            validate_paths([expected_directory])
        except RemoteError as exc:
            raise RemoteError("invalid_argument", "Expected Helper directory must be an absolute path") from exc
        conditions.append(f'test "$root" != {shlex.quote(expected_directory)}')
    if not conditions:
        return ""
    return ("rmg_storage_phase verify_identity;\nif " + " || ".join(conditions) + "; then\n"
            "printf 'error\\thelper_storage_identity_changed\\n"
            "message\\tThe execution identity or storage directory changed after review; no files were written\\n';\n"
            "exit 1; fi;\n")


def storage_command(configured, root_expression, paths):
    validate_paths(paths)
    nonce = uuid.uuid4().hex
    lines = [SUPPORT, "LC_ALL=C; export LC_ALL; rmg_storage_identity; rmg_storage_emit_identity;",
             f"rmg_storage_nonce={nonce}; rmg_storage_index=0;"]
    if paths is not None:
        lines.extend(f"rmg_storage_candidate {shlex.quote(path)} {shlex.quote(path)};" for path in paths)
    else:
        if configured == "~" or configured.startswith("~/"):
            lines.append(f"case ${{HOME-}} in /*) rmg_storage_candidate {shlex.quote(configured)} {root_expression};; "
                         f"*) rmg_storage_candidate {shlex.quote(configured)} '';; esac;")
        else:
            lines.append(f"rmg_storage_candidate {shlex.quote(configured)} {root_expression};")
        lines.append('case ${HOME-} in /*) rmg_storage_candidate "$HOME/.local/share/remote-mng" "$HOME/.local/share/remote-mng";; esac;')
        lines.append('if test -n "$rmg_storage_uid"; then\n'
                     'rmg_storage_candidate "/var/lib/remote-mng-$rmg_storage_uid" "/var/lib/remote-mng-$rmg_storage_uid";\n'
                     'rmg_storage_candidate "/data/remote-mng-$rmg_storage_uid" "/data/remote-mng-$rmg_storage_uid";\n'
                     f'rmg_storage_candidate "/tmp/remote-mng-$rmg_storage_uid-{nonce[:8]}" "/tmp/remote-mng-$rmg_storage_uid-{nonce[:8]}";\nfi;')
    lines.append("printf 'storage_probe_complete\\ttrue\\n'")
    return "\n".join(lines)


def storage_result(target, configured, parsed):
    candidates, seen = [], set()
    for index in range(8):
        prefix = f"candidate_{index}_"
        if prefix + "path" not in parsed:
            break
        candidate = {key: parsed.get(prefix + key) for key in
                     ("path", "resolved_path", "reason", "persistence", "existing_helper", "existing_jobs", "history_status")}
        candidate["resolved_path"] = candidate["resolved_path"] or None
        candidate["writable"] = {"true": True, "false": False}.get(parsed.get(prefix + "writable"))
        for key in ("existing_helper", "existing_jobs"):
            candidate[key] = candidate[key] == "true"
        if parsed.get(prefix + "probe_path"):
            candidate["probe_path"] = parsed[prefix + "probe_path"]
        identity = candidate["resolved_path"] or candidate["path"]
        if identity not in seen:
            candidates.append(candidate)
            seen.add(identity)
    return {"execution": execution(target, parsed), "configured_directory": configured,
            "candidates": candidates, "checked_at": time.time()}

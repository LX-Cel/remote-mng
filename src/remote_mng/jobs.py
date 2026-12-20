"""Durable Linux jobs, shared by CLI and MCP and independent of local sessions.

Every call uses a new remote command. The installed POSIX shell helper owns the
detached supervisor and persistent evidence; no remote Python or daemon is used.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shlex
import uuid
from contextlib import nullcontext
from importlib.resources import files
from functools import lru_cache
from typing import Any

from .errors import RemoteError, business_input_not_sent
from .helper_storage import SUPPORT, execution, installation_expectation, storage_command, storage_result, validate_paths
from .redact import Redactor, target_secrets
from .transports import diagnostic_ssh, in_diagnostic_scope, run_command

HELPER_NAME = "job-helper-v1.sh"
MAX_LOG_BYTES = 262144
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
_ENV = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_NUMERIC = {"pid", "started_at", "finished_at", "exit_code", "offset", "next_offset", "snapshot_size", "protocol",
            "storage_protocol", "free_bytes", "used_bytes", "base_offset", "script_exit_code", "script_finished_at"}
_BOOL = {"supported", "reused", "cancel_requested", "eof", "gap", "logs_deleted", "log_incomplete",
         "log_rotation", "cleanup", "cleaned", "logs_draining", "linux", "helper_present", "helper_directory_writable"}
_JOB_STATES = {"unknown", "running", "succeeded", "failed"}


@lru_cache(maxsize=1)
def _runtime_script() -> str:
    return files("remote_mng").joinpath("assets", "helper-runtime-v1.sh").read_text(encoding="utf-8")


_SHELL_ADVICE = ("Helper requires an authorized Linux POSIX shell. Unconfirmed does not mean restricted. "
                 "For a normal Linux login, select shell='auto' to verify this connection before Helper work; "
                 "keep shell='unknown' for dedicated application frontends. No installation command was sent.")
_HOME_ADVICE = ("The remote HOME is missing or is not absolute. Set helper_dir to an existing writable "
                "absolute directory approved for this device; do not assume /tmp survives reboot.")
_STORAGE_ADVICE = ("Set helper_dir to a writable directory approved for this device, or correct its permissions. "
                   "No automatic directory migration was performed; keep the old directory to query existing jobs.")


def job_directory_required(reference: dict) -> bool:
    """A rejected attempt can share its job ID with an actual remote job."""
    error = reference.get("error", {})
    return (bool(reference.get("result")) or error.get("code") == "job_id_conflict"
            or not business_input_not_sent(error))


def _job_id(value: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise RemoteError("invalid_job_id", "Job id must be 1–64 ASCII letters, digits, '.', '_' or '-', starting with a letter or digit",
                          {"business_input": "not_sent"})
    return value


def _root_expr(value: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value or "\n" in value or "\r" in value:
        raise RemoteError("invalid_helper_dir", "helper_dir must be an absolute POSIX path or a path beginning with ~/")
    if value == "~":
        return '"$HOME"'
    if value.startswith("~/"):
        return '"$HOME"/' + shlex.quote(value[2:])
    if not value.startswith("/"):
        raise RemoteError("invalid_helper_dir", "helper_dir must be an absolute POSIX path or a path beginning with ~/")
    return shlex.quote(value)


def _parse_lines(output: str) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for line in output.splitlines():
        if "\t" not in line:
            continue
        key, value = line.split("\t", 1)
        if key in _NUMERIC:
            try:
                result[key] = int(value)
            except ValueError as exc:
                raise RemoteError("helper_protocol_error", f"Invalid numeric field: {key}") from exc
        elif key in _BOOL:
            result[key] = value == "true"
        else:
            result[key] = value
    return result


class JobClient:
    def __init__(self, target: dict[str, Any]):
        self.target = target
        self.helper_dir = target.get("helper_dir", "~/.local/share/remote-mng")
        self._root = _root_expr(self.helper_dir)
        self._shell_confirmed = False

    async def _check_shell(self) -> None:
        """Before sending an installer, confirm execution with a short read-only nonce.

        The response is different from terminal echo. Never attempt to escape a
        restricted CLP, elevate privileges, or enter a device's debug mode.
        """
        if self.target.get("shell", "posix") not in ("posix", "auto"):
            raise RemoteError("helper_shell_required", "Helper requires a Linux POSIX shell",
                              {"advice": _SHELL_ADVICE, "business_input": "not_sent"})
        if self._shell_confirmed:
            return
        nonce = uuid.uuid4().hex
        # Variables and case confirm POSIX parsing too; a CLI that merely
        # implements a printf-like command is not a shell execution endpoint.
        command = f"rmg_probe={nonce}; case \"$rmg_probe\" in {nonce}) printf '__RMG_SHELL_%s__\\n' \"$rmg_probe\";; esac"
        try:
            response = await run_command(self.target, command, timeout=10)
        except RemoteError as exc:
            # A timeout can also be a network/login problem. Preserve its code
            # instead of diagnosing a restricted shell without evidence.
            raise RemoteError(exc.code, exc.message, {**exc.details,
                              "phase": "helper_shell_probe", "business_input": "not_sent",
                              "advice": ("The read-only shell check did not finish; no installer or job was sent. "
                                         "Check the connection and whether this endpoint permits a POSIX shell.")}) from exc
        if response.get("exit_code") != 0 or f"__RMG_SHELL_{nonce}__" not in response.get("stdout", "").splitlines():
            raise RemoteError("helper_shell_required", "The endpoint did not confirm POSIX shell execution",
                              {"advice": _SHELL_ADVICE, "business_input": "not_sent",
                               "exit_code": response.get("exit_code")})
        self._shell_confirmed = True

    def _root_command(self) -> str:
        guard = ""
        if self.helper_dir == "~" or self.helper_dir.startswith("~/"):
            guard = ("case ${HOME-} in /*) :;; *) "
                     "printf 'error\\thelper_home_unavailable\\nmessage\\tRemote HOME is missing or not absolute\\n'; "
                     "exit 1;; esac; ")
        return guard + f"root={self._root}; "

    def _error(self, code: str, message: str, details: dict | None = None) -> RemoteError:
        metadata = {"helper_dir": self.helper_dir,
                    "helper_path": self.helper_dir.rstrip("/") + "/" + HELPER_NAME,
                    **(details or {})}
        if code == "helper_home_unavailable":
            metadata["advice"] = _HOME_ADVICE
        elif code in {"helper_directory_unwritable", "helper_directory_unsafe", "helper_storage_unverified"}:
            metadata["advice"] = _STORAGE_ADVICE
        elif code == "missing_dependency":
            metadata.update(missing_tools=message.split(), advice=(
                "The device is missing required shell tools, including any verified BusyBox fallback. "
                "Use an approved full BusyBox build or shell environment; Helper did not run a job."))
        return RemoteError(code, message, Redactor(target_secrets(self.target)).structured(metadata))

    def _context(self, parsed: dict, response: dict | None = None) -> dict:
        result = {"execution": execution(self.target, parsed)}
        for field, name in (("resolved_helper_dir", "resolved_helper_dir"), ("install_phase", "phase"),
                            ("storage_reason", "reason"), ("directory_status", "directory_status")):
            if field in parsed:
                result[name] = parsed[field]
        if response is not None:
            output = response.get("stdout", "") + "\n" + response.get("stderr", "")
            # Telnet merges stderr into stdout. Keep bounded evidence from the
            # framed command, removing known credentials before truncation.
            result["remote_diagnostic"] = Redactor(target_secrets(self.target)).clean(output)[-4096:]
            result["exit_code"] = response.get("exit_code")
        return result

    async def storage(self, paths: list[str] | None = None) -> dict[str, Any]:
        """Probe private temporary writes without creating a final Helper directory."""
        validate_paths(paths)
        await self._check_shell()
        command = _runtime_script() + "\n" + storage_command(self.helper_dir, self._root, paths)
        response = await run_command(self.target, command, timeout=30)
        parsed = _parse_lines(response.get("stdout", ""))
        if response.get("exit_code") != 0 or parsed.get("storage_probe_complete") != "true":
            raise self._error("helper_storage_probe_failed", "Helper storage inspection did not finish",
                              self._context(parsed, response))
        return Redactor(target_secrets(self.target)).structured(storage_result(self.target, self.helper_dir, parsed))

    async def environment(self, directory: str | None = None) -> dict[str, Any]:
        """Read-only capability evidence shared by the console and CLI doctor."""
        from .target_environment import SHELL_IDENTITY_PROBE, shell_observations

        if directory is not None and (not isinstance(directory, str) or not directory.startswith("/") or
                                      any(c in directory for c in "\0\r\n")):
            raise RemoteError("invalid_directory", "Inspection directory must be an absolute POSIX path")
        await self._check_shell()
        command = _runtime_script() + "\n" + SUPPORT + "\n" + SHELL_IDENTITY_PROBE + (
            "\nrmg_storage_identity; rmg_storage_emit_identity; "
            "printf 'shell\\tposix\\n'; "
            "test -r /proc/sys/kernel/random/boot_id && printf 'linux\\ttrue\\n'; "
        ) + self._root_command() + (
            "missing=''; for tool in sh setsid cat mkdir mv chmod date sleep tail head wc base64 tr dd mkfifo rm df du awk; do "
            'rmg_has_tool "$tool" || missing="$missing $tool"; done; '
            "printf 'missing_tools\\t%s\\nruntime_mode\\t%s\\nbusybox_path\\t%s\\n' "
            '"$missing" "$RMG_RUNTIME_MODE" "$RMG_BUSYBOX"; '
            f'test -f "$root/{HELPER_NAME}" && printf \'helper_present\\ttrue\\n\'; '
            'test -d "$root" && test -w "$root" && printf \'helper_directory_writable\\ttrue\\n\'; '
            "printf 'resolved_helper_dir\\t%s\\n' \"$root\"; true"
        )
        if directory is not None:
            command += f'; test -d {shlex.quote(directory)} && test -w {shlex.quote(directory)} && printf "directory\\twritable\\n"; true'
        response = await run_command(self.target, command, timeout=15)
        result = _parse_lines(response.get("stdout", ""))
        if result.get("error"):
            details = self._context(result, response)
            if type(response.get("exit_code")) is int and result.get("shell") == "posix":
                details["environment_observations"] = shell_observations(result)
            raise self._error(result["error"], result.get("message", "Environment check failed"), details)
        if response.get("exit_code") != 0 or result.get("shell") != "posix":
            raise self._error("helper_shell_required", "The shell environment could not be inspected",
                              {"advice": _SHELL_ADVICE, **self._context(result, response)})
        result["missing_tools"] = result.get("missing_tools", "").split()
        result["execution"] = execution(self.target, result)
        result["environment_observations"] = shell_observations(result)
        return result

    async def _raw(self, arguments: list[str], script: str | None = None, timeout: float = 30) -> str:
        # Only an individual read may borrow the probe's authenticated SSH
        # connection. Never share login flows, credentials across requests, or
        # reinstall/start/cancel channels. The existing inspection scope binds
        # to this exact task + target and closes even on errors/cancellation.
        paired_read = (
            not self._shell_confirmed and not in_diagnostic_scope() and script is None
            and arguments and arguments[0] in {"status", "list", "logs"}
            and self.target.get("protocol", "ssh") == "ssh" and self.target.get("shell", "posix") == "posix"
            and not self.target.get("login_flow") and not self.target.get("login_steps")
        )
        async with diagnostic_ssh(self.target) if paired_read else nullcontext():
            await self._check_shell()
            return await self._invoke(arguments, script, timeout)

    async def _invoke(self, arguments, script, timeout):
        context = (SUPPORT + "\nrmg_storage_identity; rmg_storage_emit_identity; "
                   if arguments and arguments[0] in {"health", "probe"} else "")
        path_context = "rmg_storage_emit_path_status; " if context else ""
        command = (
            _runtime_script() + "\n" + context + self._root_command() +
            path_context +
            f'if test ! -f "$root/{HELPER_NAME}" || test ! -r "$root/{HELPER_NAME}"; then '
            "printf 'error\\thelper_not_installed\\nmessage\\tNo readable helper; no job command was executed\\n'; "
            'exit 1; fi; '
            f'rmg_shell "$root/{HELPER_NAME}" "$root" '
            + " ".join(shlex.quote(arg) for arg in arguments)
        )
        if script is not None:
            # Pass the complete request inside the exec command too, so this
            # works with Telnet transports which do not expose a stdin stream.
            command = f"printf %s {shlex.quote(script)} | " + f"( {command} )"
        response = await run_command(self.target, command, timeout=timeout)
        stdout = response.get("stdout", "")
        parsed = _parse_lines(stdout)
        if parsed.get("error"):
            raise self._error(parsed["error"], parsed.get("message", "Remote helper failed"),
                              {"action": arguments[0] if arguments else None, **self._context(parsed, response)})
        if response.get("exit_code") != 0:
            raise self._error("helper_command_failed", "Remote helper command failed; install the helper or inspect target capabilities",
                              {"stderr": response.get("stderr", "")[-4096:], **self._context(parsed, response)})
        return stdout

    async def install(self, expected_execution: dict | None = None,
                      expected_directory: str | None = None) -> dict[str, Any]:
        identity_guard = installation_expectation(expected_execution, expected_directory)
        await self._check_shell()
        payload = files("remote_mng").joinpath("assets", HELPER_NAME).read_text(encoding="utf-8")
        storage = files("remote_mng").joinpath("assets", "job-storage-v1.sh").read_text(encoding="utf-8")
        payload = payload.replace("# REMOTE_MNG_STORAGE_EXTENSION", storage)
        payload = payload.replace("# REMOTE_MNG_RUNTIME_EXTENSION", _runtime_script())
        marker = "REMOTE_MNG_" + uuid.uuid4().hex
        temporary = ".helper-" + uuid.uuid4().hex
        command = (
            _runtime_script() + "\n" + SUPPORT + "\n" +
            "LC_ALL=C; export LC_ALL; rmg_storage_identity; rmg_storage_emit_identity; umask 077; "
            "rmg_storage_phase resolve_directory;\n" + self._root_command() + "\n" +
            "printf 'resolved_helper_dir\\t%s\\n' \"$root\";\n" + identity_guard +
            "rmg_storage_phase inspect;\n"
            "rmg_storage_install_guard;\n"
            "for tool in sh cat mkdir mv chmod rm; do rmg_has_tool \"$tool\" || { "
            "printf 'error\\tmissing_dependency\\nmessage\\t%s\\n' \"$tool\"; exit 1; }; done;\n"
            'rmg_storage_phase create_directory;\n'
            'if rmg_storage_error=$(mkdir -p "$root/jobs" 2>&1); then :; else '
            'rmg_storage_error_reason "$rmg_storage_error"; rmg_storage_install_failure "$rmg_storage_reason"; fi;\n'
            'rmg_storage_install_guard;\n'
            f'temporary_path="$root/{temporary}"; final_path="$root/{HELPER_NAME}"; '
            'if test -L "$final_path" || { test -e "$final_path" && ! test -f "$final_path"; }; then '
            "printf 'error\\thelper_path_conflict\\nmessage\\tHelper script path is occupied by a directory or special file\\n'; exit 1; fi;\n"
            'trap \'rm -f "$temporary_path"\' 0;\n'
            'rmg_storage_phase write_candidate;\n'
            f'if rmg_storage_error=$( (cat > "$root/{temporary}" <<\'{marker}\'\n{payload}\n{marker}\n'
            ') 2>&1); then :; else '
            'rmg_storage_error_reason "$rmg_storage_error"; rmg_storage_install_failure "$rmg_storage_reason"; fi;\n'
            # Probe the candidate before replacing an existing installation, but
            # only the published script may supply the success response.
            'rmg_storage_phase verify_candidate;\n'
            'probe_output=$(rmg_shell "$temporary_path" "$root" probe 2>&1); probe_status=$?; '
            'if test "$probe_status" -ne 0; then printf "%s\\ninstall_phase\\t%s\\n" "$probe_output" "$rmg_install_phase"; exit 1; fi;\n'
            'rmg_storage_phase publish;\n'
            'if rmg_storage_error=$( (chmod 700 "$temporary_path" && mv -f "$temporary_path" "$final_path") 2>&1); then :; else '
            'rmg_storage_error_reason "$rmg_storage_error"; rmg_storage_install_failure "$rmg_storage_reason"; fi;\n'
            'if test ! -f "$final_path" || test ! -r "$final_path"; then '
            "printf 'error\\thelper_install_unverified\\nmessage\\tPublished helper is not a readable regular file\\n'; exit 1; fi;\n"
            'rmg_storage_phase verify_published;\n'
            'if rmg_shell "$final_path" "$root" probe; then rmg_storage_phase verified; '
            'printf "directory_status\\twrite_verified\\n"; else exit 1; fi'
        )
        response = await run_command(self.target, command, timeout=30)
        parsed = _parse_lines(response.get("stdout", ""))
        if response.get("exit_code") != 0 or parsed.get("error"):
            raise self._error(parsed.get("error", "helper_install_failed"), parsed.get("message", "Failed to install remote helper"),
                              {"stderr": response.get("stderr", "")[-4096:], **self._context(parsed, response)})
        if parsed.get("protocol") != 1 or not parsed.get("supported"):
            raise self._error("helper_protocol_error", "Helper did not confirm protocol and capabilities", self._context(parsed, response))
        return {"installed": True, "verified": True, "helper_dir": self.helper_dir, "protocol": 1,
                **self._context(parsed),
                **{key: parsed[key] for key in ("resolved_helper_dir", "helper_path", "runtime_mode", "busybox_path") if key in parsed}}

    async def inspect(self) -> dict[str, Any]:
        """Probe an already installed helper without changing remote files."""
        return _parse_lines(await self._raw(["probe"], timeout=15))

    async def health(self) -> dict[str, Any]:
        result = _parse_lines(await self._raw(["health"], timeout=15))
        result.update(helper_dir=self.helper_dir,
                      execution=execution(self.target, result),
                      max_log_bytes=self.target.get("helper_max_log_bytes", 16777216),
                      min_free_bytes=self.target.get("helper_min_free_bytes", 8388608))
        result["space_ready"] = result.get("free_bytes", 0) >= result["min_free_bytes"]
        return result

    async def cleanup(self, job_ids: list[str], apply: bool = False, expected_plan: str | None = None) -> dict[str, Any]:
        """Delete only logs of explicitly selected terminal jobs; keep IDs and exit evidence."""
        if not isinstance(apply, bool):
            raise RemoteError("invalid_cleanup", "apply must be a boolean")
        if not isinstance(job_ids, list) or not 1 <= len(job_ids) <= 100 or len(set(job_ids)) != len(job_ids):
            raise RemoteError("invalid_job_ids", "Select 1 to 100 distinct job IDs")
        records = []
        for job_id in sorted(job_ids):
            status = await self.status(_job_id(job_id))
            eligible = status.get("state") in {"succeeded", "failed"} and "exit_code" in status
            records.append({"job_id": job_id, "state": status.get("state"), "eligible": eligible,
                            "exit_code": status.get("exit_code"), "finished_at": status.get("finished_at"),
                            "logs_deleted": status.get("logs_deleted", False)})
        # Bind the reviewed endpoint and route/configuration without exposing
        # credentials or their references in the cleanup response. Manager
        # targets have already been normalized by Config; canonical JSON also
        # makes dictionary key order irrelevant for direct JobClient callers.
        try:
            target_fingerprint = hashlib.sha256(json.dumps(self.target, sort_keys=True, separators=(",", ":"),
                                                          ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()
        except (TypeError, ValueError) as exc:
            raise RemoteError("invalid_target", "Cleanup requires a serializable target configuration") from exc
        plan = {"helper_dir": self.helper_dir, "target_fingerprint": target_fingerprint, "jobs": records, "scope": "logs_only",
                "kept": ["job_id", "request_identity", "exit_status"]}
        digest = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
        plan.update(plan_id=digest, applied=False)
        if not apply:
            return plan
        if not expected_plan or expected_plan != digest:
            raise RemoteError("cleanup_conflict", "Preview changed or missing; obtain a fresh cleanup preview", {"plan": plan})
        if not all(item["eligible"] for item in records):
            raise RemoteError("job_not_terminal", "Active or unknown jobs cannot be cleaned", {"plan": plan})
        cleaned = []
        for item in records:
            evidence = f'{item["exit_code"]} {item["finished_at"]}'
            try:
                cleaned.append(_parse_lines(await self._raw(["cleanup", item["job_id"], evidence])))
            except RemoteError as exc:
                raise RemoteError(exc.code, exc.message, {**exc.details, "cleaned": cleaned, "plan_id": digest}) from exc
        return {**plan, "applied": True, "results": cleaned}

    async def start(self, command: str, cwd: str | None = None, env: dict[str, str] | None = None, job_id: str | None = None) -> dict[str, Any]:
        job_id = _job_id(job_id if job_id is not None else uuid.uuid4().hex)
        if not isinstance(command, str) or not command.strip() or "\x00" in command:
            raise RemoteError("invalid_command", "A nonempty command without NUL bytes is required", {"business_input": "not_sent"})
        lines = ["#!/bin/sh"]
        if env is not None and (not isinstance(env, dict) or any(not isinstance(key, str) for key in env)):
            raise RemoteError("invalid_environment", "Environment must be a mapping of string names to string values", {"business_input": "not_sent"})
        for key, value in sorted((env or {}).items()):
            if not _ENV.fullmatch(key) or not isinstance(value, str) or "\x00" in value:
                raise RemoteError("invalid_environment", "Environment names must be shell identifiers and values must be strings without NUL bytes",
                                  {"business_input": "not_sent"})
            lines.append(f"export {key}={shlex.quote(value)}")
        if cwd is not None:
            if not isinstance(cwd, str) or not cwd or "\x00" in cwd:
                raise RemoteError("invalid_cwd", "cwd must be a nonempty POSIX path without NUL bytes", {"business_input": "not_sent"})
            directory = "./" + cwd if cwd.startswith("-") else cwd
            lines.append(f"cd {shlex.quote(directory)} || exit 125")
        lines.append(command)
        script = "\n".join(lines) + "\n"
        digest = hashlib.sha256(script.encode("utf-8")).hexdigest()
        submission_attempted = False
        try:
            capabilities = await self.inspect()
            if (capabilities.get("protocol") != 1 or not capabilities.get("supported") or
                    capabilities.get("storage_protocol", 0) < 1 or not capabilities.get("log_rotation")):
                raise RemoteError("helper_upgrade_required", "Install the current helper before submitting new jobs; no job command was executed",
                                  {"business_input": "not_sent", "capabilities": capabilities})
            submission_attempted = True
            result = _parse_lines(await self._raw(["start", job_id, digest,
                str(self.target.get("helper_max_log_bytes", 16777216)),
                str(self.target.get("helper_min_free_bytes", 8388608))], script=script))
        except RemoteError as exc:
            # The caller must retain this id after lost acknowledgement. A new
            # id would permit duplicate execution and is never retried here.
            details = dict(getattr(exc, "details", None) or {})
            if not submission_attempted:
                details["business_input"] = "not_sent"
            details.update(job_id=job_id, recovery=(
                "Install the helper, then repeat the same job and step IDs; no job command was executed"
                if exc.code in {"helper_not_installed", "helper_upgrade_required"} else
                "Choose a new ID for different work; this ID belongs to another request"
                if exc.code == "job_id_conflict" else
                "Resolve the shell or helper capability issue, then repeat the same job id; no job command was executed"
                if details.get("business_input") == "not_sent" else
                "Query this job id before submitting new work; the remote command may have started"))
            raise RemoteError(exc.code, str(exc), details=details) from exc
        return self._confirmed_job(job_id, result)

    @staticmethod
    def _confirmed_job(job_id: str, result: dict) -> dict:
        # A cancellation request sets a separate flag. Its job still reports
        # one of the four states emitted by job_status in Helper protocol v1.
        if result.get("job_id") != job_id or result.get("state") not in _JOB_STATES:
            raise RemoteError("helper_protocol_error", "Helper did not confirm this job's state", {"job_id": job_id})
        return result

    async def status(self, job_id: str) -> dict[str, Any]:
        result = _parse_lines(await self._raw(["status", _job_id(job_id)]))
        return self._confirmed_job(job_id, result)

    async def list(self) -> list[dict[str, Any]]:
        raw = await self._raw(["list"])
        records: list[dict[str, Any]] = []
        block: list[str] | None = None
        for line in raw.splitlines():
            if line == "record\tbegin":
                block = []
            elif line == "record\tend" and block is not None:
                records.append(_parse_lines("\n".join(block)))
                block = None
            elif block is not None:
                block.append(line)
        return records

    async def logs(self, job_id: str, stream: str = "stdout", offset: int = 0, limit: int = 65536) -> dict[str, Any]:
        _job_id(job_id)
        if stream not in {"stdout", "stderr", "launcher"}:
            raise RemoteError("invalid_stream", "Stream must be stdout, stderr, or launcher")
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0 or offset > 2**53 - 1:
            raise RemoteError("invalid_log_range", "offset must be a nonnegative integer below 2^53")
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_LOG_BYTES:
            raise RemoteError("invalid_log_range", f"limit must be 1–{MAX_LOG_BYTES} bytes")
        result = _parse_lines(await self._raw(["logs", job_id, stream, str(offset), str(limit)]))
        try:
            data = base64.b64decode(result.get("data_base64", ""), validate=True)
        except ValueError as exc:
            raise RemoteError("helper_protocol_error", "Invalid base64 log payload") from exc
        if len(data) != result.get("next_offset", 0) - result.get("offset", 0):
            raise RemoteError("log_changed_during_read", "Log size changed during reading; inspect the remote log")
        result["data"] = data.decode(self.target.get("encoding", "utf-8"), errors="replace")
        return result

    async def cancel(self, job_id: str) -> dict[str, Any]:
        return _parse_lines(await self._raw(["cancel", _job_id(job_id)]))

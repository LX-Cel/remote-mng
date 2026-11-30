"""Explicit, read-only capability checks with actionable, credential-free results."""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, contextmanager
import os
from pathlib import Path
import time
from time import monotonic

from . import __version__, transports
from .errors import RemoteError
from .jobs import JobClient
from .runtime import management_home
from .skill_install import skill_status
from .redact import Redactor, target_secrets
from .credentials import authentication
from .target_environment import declared_profile, environment_report, get_environment, inspect_terminal_entry, inspection_id
from .transport_errors import transport_error


STAGES = ("credentials", "connection", "environment", "helper", "helper_storage", "sftp")


def validate_directory(directory):
    if directory is not None and (not isinstance(directory, str) or not directory.startswith("/")
                                  or any(c in directory for c in "\0\r\n")):
        raise RemoteError("invalid_directory", "Inspection directory must be an absolute POSIX path")


class InspectionTiming:
    def __init__(self, changed=None):
        self.started = monotonic()
        self.finished = None
        self.stages = {name: {"name": name, "state": "pending", "elapsed_ms": None} for name in STAGES}
        self.stage_started = None
        self.changed = changed

    def snapshot(self):
        now = self.finished if self.finished is not None else monotonic()
        stages = [dict(row) for row in self.stages.values()]
        for row in stages:
            if row["state"] == "running":
                row["elapsed_ms"] = round((now - self.stage_started) * 1000)
        return {"elapsed_ms": round((now - self.started) * 1000), "stages": stages}

    def _publish(self):
        if self.changed:
            self.changed(self.snapshot())

    @contextmanager
    def measure(self, name, checks):
        """Measure actual probe work; derive the outcome from its diagnostic checks."""
        row = self.stages[name]
        first = len(checks)
        self.stage_started = monotonic()
        row["state"] = "running"
        self._publish()
        try:
            yield
        except asyncio.CancelledError:
            row["state"] = "unknown"
            raise
        except Exception:
            row["state"] = "fail"
            raise
        else:
            states = {check["state"] for check in checks[first:]}
            row["state"] = next((state for state in ("fail", "warning", "unknown", "pass") if state in states), "not_checked")
        finally:
            if row["state"] != "not_checked":
                row["elapsed_ms"] = round((monotonic() - self.stage_started) * 1000)
            self.stage_started = None
            self._publish()

    def skip(self, *names):
        for name in names:
            self.stages[name]["state"] = "not_checked"
        self._publish()

    def finish(self):
        if self.finished is None:
            self.finished = monotonic()
            for row in self.stages.values():
                if row["state"] == "pending":
                    row["state"] = "not_checked"
        return self.snapshot()


def check(name, state, message, advice=None, **details):
    return {"name": name, "state": state, "message": message,
            **({"advice": advice} if advice else {}), **details}


async def local_doctor(home=None, claude_dir=None, *, core_only=False):
    root = management_home(home).expanduser().resolve()
    checks = [check("tool", "pass", f"remote-mng {__version__}", version=__version__)]
    try:
        skill = {"integrity": "not_selected", "installed": False} if core_only else skill_status(claude_dir)
        integrity = skill.get("integrity")
        available = (integrity == "verified" and skill.get("binding_exists")
                     and skill.get("package_version") == __version__)
        unconfigured = integrity in {"not_selected", "absent"}
        checks.append(check("skill", "pass" if available else "not_checked" if unconfigured else "warning",
                            "Legacy Claude Code Skill is optional" if unconfigured else "Skill installation inspected",
                            None if available or unconfigured else "Check rmg skill status; preserve any local edits.",
                            optional=True, integrity=integrity, installed=skill.get("installed"),
                            version=skill.get("package_version")))
    except (RemoteError, OSError):
        checks.append(check("skill", "warning", "Skill installation could not be inspected",
                            "Check rmg skill status; preserve any local edits.", optional=True))
    info_path = root / "runtime/server.json"
    if info_path.is_file():
        try:
            from .client import Client
            client = Client(root, autostart=False)
            info = client.info()
            status = await client.request(info, "server.status", timeout=3) if info else None
            if status:
                compatible = status.get("version") == __version__
                checks.append(check("daemon", "pass" if compatible else "fail", "Local daemon is running",
                                    None if compatible else "Review active sessions, then stop/start the daemon to use the installed version.",
                                    version=status.get("version"), sessions=status.get("sessions", 0)))
            else:
                raise ValueError("invalid runtime")
        except (RemoteError, OSError, ValueError, TypeError):
            checks.append(check("daemon", "warning", "No responding local daemon",
                                "The next remote CLI operation will try to start it; use rmg server start to diagnose startup."))
    else:
        checks.append(check("daemon", "not_checked", "Daemon has not been started; this diagnostic does not start it"))
    return {"version": __version__, "state": "needs_attention" if any(
                c["state"] in {"fail", "warning"} and not c.get("optional") for c in checks) else "ready",
            "checked_at": time.time(), "home": str(root), "checks": checks, "remote_checked": False}


def _credential_checks(cfg, checks):
    for reference in authentication(cfg)["references"]:
        if reference.get("storage") == "persistent":
            checks.append(check("saved_credential_" + reference["field"],
                                "pass" if reference["available"] else "fail",
                                "Saved credential is available" if reference["available"] else
                                "Credential vault is locked" if reference.get("locked") else "Saved credential is unavailable",
                                None if reference["available"] else "Unlock the credential vault or update this device's password in the console."))
        if reference.get("storage") == "memory":
            checks.append(check("temporary_credential_" + reference["field"],
                                "pass" if reference["available"] else "fail",
                                "Temporary credential is available" if reference["available"] else "Temporary credential expired",
                                None if reference["available"] else "Enter the credential again in the console; values are never stored on disk."))
    # Validate only referenced credentials, without copying their values to diagnostics.
    credential_configs = [cfg]
    if cfg.get("transfer"):
        credential_configs.append({**cfg, **cfg["transfer"], "protocol": "ssh"})
    for entry in list(credential_configs):
        if entry.get("jump"):
            credential_configs.append(entry["jump"])
    for entry in list(credential_configs):
        if entry.get("proxy"):
            credential_configs.append(entry["proxy"])
    for index, entry in enumerate(credential_configs):
        for name in ("password_env", "passphrase_env", "username_env"):
            key = entry.get(name)
            if key:
                present = bool(os.environ.get(key))
                checks.append(check(f"credential_{index}_{name}", "pass" if present else "fail",
                                    "Referenced environment credential is present" if present else "Referenced environment credential is missing",
                                    None if present else "Set the referenced variable before starting the daemon; restart only after reviewing active sessions."))
        for key_path in entry.get("client_keys") or []:
            present = Path(key_path).expanduser().is_file()
            checks.append(check(f"key_file_{index}", "pass" if present else "fail",
                                "Private-key file exists" if present else "Private-key file is missing",
                                None if present else "Correct the configured client_keys path."))


async def _connection(manager, target, cfg, need_entry, resources, redactor, checks):
    terminal = None
    try:
        connection, terminal = await manager.open_check_connection(target, cfg, resources, need_terminal=need_entry)
        message = ("SSH authentication succeeded" if cfg["protocol"] == "ssh" else
                   "Configured terminal login flow completed" if cfg.get("login_steps") or cfg.get("login_flow")
                   else "Telnet connection opened")
        checks.append(check("connection", "pass", message))
    except Exception as exc:
        code = exc.code if isinstance(exc, RemoteError) else "connection_failed"
        error = exc if isinstance(exc, RemoteError) else transport_error(exc, "Connection", stage="tcp")
        failure = error.as_dict()
        failure = redactor.structured(failure)
        connection = {"connected": False, "error_code": code, "error": failure}
        checks.append(check("connection", "fail", "Connection could not be verified",
                            "Check the recorded failure stage and recovery actions before retrying.", code=code,
                            diagnostic=failure.get("details", {}).get("diagnostic")))
    return connection, terminal


async def _identify_entry(terminal, timeout, checks):
    try:
        observed, shell_candidate = await inspect_terminal_entry(terminal, timeout)
    except Exception as exc:
        # Login is already confirmed. An unreadable entry cannot authorize a
        # shell probe, and a separate file endpoint can still be inspected.
        code = exc.code if isinstance(exc, RemoteError) else "entry_probe_failed"
        checks.append(check("terminal_entry", "warning", "Terminal entry inspection failed", code=code))
        return {}, False
    if observed:
        checks.append(check("terminal_entry", "pass", "BMC management entry observed"))
        if "firmware" not in observed:
            checks.append(check("management_version", "unknown", "Firmware version could not be confirmed"))
    elif not shell_candidate:
        checks.append(check("terminal_entry", "unknown", "Terminal entry could not be identified"))
    return observed, shell_candidate


async def _environment(helper, directory, checks):
    try:
        result = await helper.environment(directory)
        observed = result.get("environment_observations", {})
        missing = result["missing_tools"]
        shell_ok = result.get("shell") == "posix"
        checks.append(check("posix_shell", "pass" if shell_ok else "fail", "Shell probe completed" if shell_ok else "Configured POSIX shell could not be confirmed"))
        capable = shell_ok and result.get("linux") is True and not missing
        checks.append(check("job_dependencies", "pass" if capable else "warning", "Linux helper prerequisites checked",
                            None if capable else "Durable jobs require Linux /proc and the missing shell tools.",
                            missing_tools=missing, runtime_mode=result.get("runtime_mode"), busybox_path=result.get("busybox_path")))
        checks.append(check("helper_directory", "pass" if result.get("helper_directory_writable") else "not_checked",
                            "Existing helper directory write access checked; no files were created",
                            resolved_helper_dir=result.get("resolved_helper_dir")))
        if directory:
            writable = result.get("directory") == "writable"
            checks.append(check("directory", "pass" if writable else "fail", "Directory exists and is writable" if writable else "Directory is missing or not writable",
                                None if writable else "Review the deployment directory and remote account permissions.", directory=directory))
        return result, observed
    except RemoteError as exc:
        observed = exc.details.get("environment_observations", {})
        checks.append(check("posix_shell" if exc.code == "helper_shell_required" else "shell_probe", "fail",
                            "Capability probe could not be completed",
                            exc.details.get("advice", "Inspect target shell compatibility and connection stability."),
                            code=exc.code, error=exc.as_dict()))
        checks.append(check("helper", "warning", exc.message,
                            exc.details.get("advice", "Resolve the environment issue before installing or querying Helper."),
                            code=exc.code, error=exc.as_dict()))
        return {}, observed


async def _helper_checks(helper, environment, cfg, checks, timing):
    probe = None
    supported = False
    with timing.measure("helper", checks):
        if environment.get("helper_present"):
            try:
                probe = await helper.inspect()
                supported = probe.get("protocol") == 1 and probe.get("supported") is True
                checks.append(check("helper", "pass" if supported else "warning", "Installed helper protocol checked",
                                    None if supported else "Install the helper supplied with this tool.", protocol=probe.get("protocol")))
            except RemoteError as exc:
                checks.append(check("helper", "warning", "Installed helper could not confirm support",
                                    exc.details.get("advice", "Review target capabilities before reinstalling the helper."),
                                    code=exc.code, error=exc.as_dict()))
        else:
            checks.append(check("helper", "warning", "Durable-job helper is not installed",
                                "Use rmg helper install TARGET when durable jobs are needed."))
    if supported and probe.get("storage_protocol") == 1 and probe.get("log_rotation") is True:
        with timing.measure("helper_storage", checks):
            try:
                health = await helper.health()
                free = health.get("free_bytes")
                enough = isinstance(free, int) and free >= cfg.get("helper_min_free_bytes", 8 * 1024 * 1024)
                checks.append(check("helper_storage", "pass" if enough else "warning", "Remote helper storage inspected",
                                    None if enough else "Inspect terminal jobs and preview explicit cleanup; preserve active and unknown jobs.", **health))
            except RemoteError as exc:
                checks.append(check("helper_storage", "warning", "Remote helper storage could not be inspected",
                                    exc.details.get("advice", "Review the helper and its storage before submitting jobs."),
                                    code=exc.code, error=exc.as_dict()))
    else:
        if probe is not None:
            checks.append(check("helper_storage", "warning", "Installed helper does not support the current storage protocol and log rotation",
                                "Existing jobs remain queryable; install the bundled helper before submitting new jobs."))
        timing.skip("helper_storage")


async def _inspect_sftp(cfg, checks, timing):
    if cfg["protocol"] == "ssh" or cfg.get("transfer"):
        with timing.measure("sftp", checks):
            try:
                transfer_cfg = transports._transfer_target(cfg)
                async with transports.ssh_connection(transfer_cfg, file_channel=True) as conn:
                    async with asyncio.timeout(transfer_cfg.get("connect_timeout", 15)):
                        async with conn.start_sftp_client():
                            transports.report_connected(cfg, "file")
                    checks.append(check("sftp", "pass", "SFTP subsystem opened; no file was written"))
            except Exception as exc:
                error = exc if isinstance(exc, RemoteError) else transport_error(exc, "SFTP channel", stage="sftp")
                checks.append(check("sftp", "warning", "SFTP could not be verified",
                                    "Check the independent file-transfer endpoint; a menu shell does not establish an SFTP destination.",
                                    code=error.code, diagnostic=error.details.get("diagnostic")))
    else:
        checks.append(check("sftp", "not_checked", "No SSH file-transfer endpoint is configured"))
        timing.skip("sftp")
    checks.append(check("scp", "not_checked", "Legacy SCP transfer was not exercised by this read-only check"))


async def inspect_target(manager, target, directory=None, *, timing=None, expected_binding=None, expected_profile=None):
    validate_directory(directory)
    with manager.config.lock:
        binding = manager.target_check_binding(target)
        declared = declared_profile(manager, binding)
        if expected_binding is not None and (binding != expected_binding or declared != expected_profile):
            raise RemoteError("target_binding_changed", "The target changed before inspection started")
        cfg = manager.connection_target(target, "check", binding)
    redactor = Redactor(target_secrets(cfg))
    checks = []
    timing = timing or InspectionTiming()
    observed = {}
    with timing.measure("credentials", checks):
        _credential_checks(cfg, checks)
    async with transports.diagnostic_ssh(cfg):
        management = cfg.get("shell") not in ("posix", "auto") or declared == "ibmc-cli"
        need_entry = management or cfg.get("shell") == "auto"
        environment = {}
        async with AsyncExitStack() as resources:
            with timing.measure("connection", checks):
                connection, terminal = await _connection(manager, target, cfg, need_entry, resources, redactor, checks)
            if connection.get("connected"):
                with timing.measure("environment", checks):
                    if need_entry and terminal is not None:
                        observed, shell_candidate = await _identify_entry(terminal, cfg["connect_timeout"], checks)
                        management = management or not shell_candidate
                    if terminal is not None:
                        await resources.aclose()
                    if management:
                        checks.append(check("posix_shell", "not_checked", "No POSIX shell candidate was selected; no shell commands were sent"))
                        checks.append(check("helper", "not_checked", "Helper requires a confirmed POSIX terminal",
                                            "Use an authorized POSIX shell endpoint for durable jobs.", code="helper_shell_required"))
                    else:
                        helper = JobClient(cfg)
                        environment, observed = await _environment(helper, directory, checks)
        if connection.get("connected"):
            if environment:
                await _helper_checks(helper, environment, cfg, checks, timing)
            else:
                timing.skip("helper", "helper_storage")
            await _inspect_sftp(cfg, checks, timing)
    state = "needs_attention" if any(c["state"] in {"fail", "warning"} for c in checks) else "ready"
    result = {"target": target, **binding, "state": state, "checked_at": time.time(), "connection": connection,
              "checks": checks, "scope": "read_only_probe", "shell_declared": cfg.get("shell"),
              "job_ready": cfg.get("shell") in ("posix", "auto")
                           and all(any(c["name"] == name and c["state"] == "pass" for c in checks)
                                   for name in ("helper", "helper_storage", "job_dependencies", "posix_shell"))
                           and not any(c["name"] in ("helper", "job_dependencies", "helper_storage", "posix_shell")
                                       and c["state"] in ("fail", "warning") for c in checks)}
    with manager.config.lock:
        if manager.target_check_binding(target) != binding or declared_profile(manager, binding) != declared:
            raise RemoteError("target_binding_changed", "Device configuration or selected environment changed; repeat the inspection")
        result = redactor.structured(result)
        for fact in observed.values():
            fact["value"] = redactor.structured(fact["value"])
        previous = get_environment(manager, target)["environment"] if declared != "auto" else None
        result.update(timing.finish())
        result["environment"] = environment_report(observed, declared, cfg["protocol"], result["checked_at"], previous)
        key = inspection_id(target, binding["target_generation"])
        manager.store.put({"id": key, "kind": "target_inspection", **result})
        return result

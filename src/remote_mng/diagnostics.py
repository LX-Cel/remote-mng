"""Explicit, read-only capability checks with actionable, credential-free results."""
from __future__ import annotations

import os
from pathlib import Path
import time

from . import __version__, transports
from .errors import RemoteError
from .jobs import JobClient
from .skill_install import skill_status
from .redact import Redactor, target_secrets
from .credentials import authentication
from .target_environment import declared_profile, environment_report, get_environment, inspection_id


def check(name, state, message, advice=None, **details):
    return {"name": name, "state": state, "message": message,
            **({"advice": advice} if advice else {}), **details}


async def local_doctor(home=None, claude_dir=None):
    root = Path(home or os.environ.get("RMG_HOME") or Path.home() / ".remote-mng").expanduser().resolve()
    checks = [check("tool", "pass", f"remote-mng {__version__}", version=__version__)]
    try:
        skill = skill_status(claude_dir)
        valid = (skill.get("integrity") == "verified" and skill.get("binding_exists")
                 and skill.get("package_version") == __version__)
        checks.append(check("skill", "pass" if valid else "warning", "Skill installation inspected",
                            None if valid else "Run rmg skill install in the persistent tool environment.",
                            integrity=skill.get("integrity"), installed=skill.get("installed"),
                            version=skill.get("package_version")))
    except (RemoteError, OSError):
        checks.append(check("skill", "warning", "Skill installation could not be inspected",
                            "Check rmg skill status; preserve any local edits."))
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
    return {"version": __version__, "state": "needs_attention" if any(c["state"] in {"fail", "warning"} for c in checks) else "ready",
            "checked_at": time.time(), "home": str(root), "checks": checks, "remote_checked": False}


async def inspect_target(manager, target, directory=None):
    binding = manager.target_check_binding(target)
    declared = declared_profile(manager, binding)
    cfg = manager.config.target(target, "check")
    redactor = Redactor(target_secrets(cfg))
    checks = []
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
    connection = {"connected": None}
    observed = {}
    management = cfg.get("shell") not in ("posix", "auto") or declared == "ibmc-cli"
    try:
        if management or cfg.get("shell") == "auto":
            connection = await manager.target_check(target, inspect_management=True)
            shell_candidate = connection.pop("shell_candidate", False)
            management = management or not shell_candidate
        else:
            connection = await manager.target_check(target)
        observed = connection.pop("management_environment", {})
        checks.append(check("connection", "pass", "Authenticated connection succeeded"))
    except Exception as exc:
        code = exc.code if isinstance(exc, RemoteError) else "connection_failed"
        failure = exc.as_dict() if isinstance(exc, RemoteError) else transports._error(exc, "Connection", stage="tcp").as_dict()
        failure = redactor.structured(failure)
        connection = {"connected": False, "error_code": code, "error": failure}
        checks.append(check("connection", "fail", "Connection could not be verified",
                            "Check the recorded failure stage and recovery actions before retrying.", code=code,
                            diagnostic=failure.get("details", {}).get("diagnostic")))
    if connection.get("connected"):
        if not management:
            helper = JobClient(cfg)
            if directory is not None:
                if not isinstance(directory, str) or not directory.startswith("/") or any(c in directory for c in "\0\r\n"):
                    raise RemoteError("invalid_directory", "Inspection directory must be an absolute POSIX path")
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
                if result.get("helper_present"):
                    try:
                        probe = await helper.inspect()
                        supported = probe.get("protocol") == 1 and probe.get("supported") is True
                        checks.append(check("helper", "pass" if supported else "warning", "Installed helper protocol checked",
                                            None if supported else "Install the helper supplied with this tool.", protocol=probe.get("protocol")))
                        if supported and probe.get("storage_protocol") == 1 and probe.get("log_rotation") is True:
                            health = await helper.health()
                            free = health.get("free_bytes")
                            enough = isinstance(free, int) and free >= cfg.get("helper_min_free_bytes", 8 * 1024 * 1024)
                            checks.append(check("helper_storage", "pass" if enough else "warning", "Remote helper storage inspected",
                                                None if enough else "Inspect terminal jobs and preview explicit cleanup; preserve active and unknown jobs.", **health))
                        else:
                            checks.append(check("helper_storage", "warning", "Installed helper does not support the current storage protocol and log rotation",
                                                "Existing jobs remain queryable; install the bundled helper before submitting new jobs."))
                    except RemoteError as exc:
                        checks.append(check("helper", "warning", "Installed helper could not confirm support",
                                            exc.details.get("advice", "Review target capabilities before reinstalling the helper."),
                                            code=exc.code, error=exc.as_dict()))
                else:
                    checks.append(check("helper", "warning", "Durable-job helper is not installed", "Use rmg helper install TARGET when durable jobs are needed."))
                checks.append(check("helper_directory", "pass" if result.get("helper_directory_writable") else "not_checked",
                                    "Existing helper directory write access checked; no files were created",
                                    resolved_helper_dir=result.get("resolved_helper_dir")))
                if directory:
                    writable = result.get("directory") == "writable"
                    checks.append(check("directory", "pass" if writable else "fail", "Directory exists and is writable" if writable else "Directory is missing or not writable",
                                        None if writable else "Review the deployment directory and remote account permissions.", directory=directory))
            except RemoteError as exc:
                observed = exc.details.get("environment_observations", observed)
                checks.append(check("posix_shell" if exc.code == "helper_shell_required" else "shell_probe", "fail",
                                    "Capability probe could not be completed",
                                    exc.details.get("advice", "Inspect target shell compatibility and connection stability."),
                                    code=exc.code, error=exc.as_dict()))
                checks.append(check("helper", "warning", exc.message,
                                    exc.details.get("advice", "Resolve the environment issue before installing or querying Helper."),
                                    code=exc.code, error=exc.as_dict()))
        else:
            checks.append(check("posix_shell", "not_checked", "No POSIX shell candidate was selected; no shell commands were sent"))
            checks.append(check("helper", "not_checked", "Helper requires a confirmed POSIX terminal",
                                "Use an authorized POSIX shell endpoint for durable jobs.", code="helper_shell_required"))
        if cfg["protocol"] == "ssh" or cfg.get("transfer"):
            conn = None
            try:
                transfer_cfg = transports._transfer_target(cfg)
                conn = await transports.connect_ssh(transfer_cfg)
                async with conn.start_sftp_client():
                    checks.append(check("sftp", "pass", "SFTP subsystem opened; no file was written"))
            except Exception as exc:
                error = exc if isinstance(exc, RemoteError) else transports._error(exc, "SFTP channel", stage="sftp")
                checks.append(check("sftp", "warning", "SFTP could not be verified", "Check the independent file-transfer endpoint; a menu shell does not establish an SFTP destination.",
                                    code=error.code, diagnostic=error.details.get("diagnostic")))
            finally:
                if conn:
                    await transports._close_ssh(conn)
        else:
            checks.append(check("sftp", "not_checked", "No SSH file-transfer endpoint is configured"))
        checks.append(check("scp", "not_checked", "Legacy SCP transfer was not exercised by this read-only check"))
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
        result["environment"] = environment_report(observed, declared, cfg["protocol"], result["checked_at"], previous)
        key = inspection_id(target, binding["target_generation"])
        manager.store.put({"id": key, "kind": "target_inspection", **result})
        return result

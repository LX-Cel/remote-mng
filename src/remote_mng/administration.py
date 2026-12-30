"""Reviewed local configuration and explicit SSH identity enrollment.

The web console and Agent RPC share these transactions. Reading this module's
state never connects to a target; only hostkey.probe performs a network probe.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import time
import uuid

import asyncssh

from .config import ConsoleSettings, Target, atomic_json
from .credentials import CredentialVault, authentication
from .device_groups import DeviceGroups, GROUP_FIELDS
from .device_names import display_name, script_name
from .device_packages import DevicePackages
from .errors import RemoteError
from .password_requests import (
    CONNECTION_ENDPOINTS, PASSWORD_ENDPOINTS, password_config, password_endpoints, require_temporary_login,
)
from .host_identity import managed_key_path, match_host_keys, retain_host_keys, same_connection
from .session_identity import REQUEST_SOURCE
from .ssh_onboarding import endpoint_port, preview_connection, preview_ssh
from .target_lifecycle import changed_channels, track_remote
from .transports import _transfer_target, file_endpoint


_NAME = re.compile(r"[\w.-]{1,80}\Z")
_DOCUMENT_FIELDS = {"targets", "profiles", "settings", "operation_templates", "testing"}


def _name(value):
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise RemoteError("invalid_name", "Names must contain 1..80 letters, digits, '.', '_' or '-'")
    return value


def _merge(before, patch):
    result = copy.deepcopy(before)
    for key, value in patch.items():
        if value is None:
            result.pop(key, None)
        elif isinstance(value, dict):
            result[key] = _merge(result.get(key, {}) if isinstance(result.get(key), dict) else {}, value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _diff(before, after, prefix=""):
    result = []
    for key in sorted(set(before) | set(after)):
        path = f"{prefix}.{key}" if prefix else key
        old, new = before.get(key), after.get(key)
        if old == new:
            continue
        if isinstance(old, dict) and isinstance(new, dict):
            result.extend(_diff(old, new, path))
        else:
            result.append({"field": path, "before": old, "after": new})
    return result


def _account_summary(config):
    files = file_endpoint(config)
    transfer = _transfer_target(config) if files["available"] and config.get("transfer") else None
    # Report the editable source, never expand inherited fields into a second copy.
    key_endpoints = {}
    if files["available"]:
        effective = transfer or config
        overrides = config.get("transfer") or {}
        if effective.get("client_keys"):
            key_endpoints["target"] = "transfer" if "client_keys" in overrides else "login"
        if (effective.get("jump") or {}).get("client_keys"):
            key_endpoints["jump"] = "transfer.jump" if "jump" in overrides else "jump"
    return {"authentication": authentication(config), "file_endpoint": files,
            "file_key_endpoints": key_endpoints, "password_endpoints": password_endpoints(config, transfer)}


def cached_observations(manager, name, generation, fingerprint):
    from .console_http import public_target_report
    from .redact import public_record
    binding = manager.target_check_binding(name, generation, fingerprint)
    checks = manager.store.latest_target_checks([(name, generation, fingerprint)])
    report = checks.get((name, "target_inspection"))
    return {**binding, "inspection": public_target_report(report) if report else None,
            "storage": public_record(checks.get((name, "storage_health")))}


class Administration:
    def __init__(self, manager):
        self.manager = manager
        self.config = manager.config
        self.device_groups = DeviceGroups(manager)
        self.device_packages = DevicePackages(manager, self.device_groups)
        self.vault = CredentialVault(self.config.home)
        self.probes = {}
        self._apply_settings(self.config.read().get("settings", {}))

    def close(self):
        self.vault.clear()
        self.probes.clear()

    def _apply_settings(self, value):
        try:
            settings = ConsoleSettings.model_validate(value).model_dump()
        except ValueError as exc:
            raise RemoteError("invalid_settings", "Invalid console settings") from exc
        self.manager.store.max_log_bytes = settings["local_log_max_bytes"]
        return settings

    def _audit(self, action, *, name=None, revision=None, fields=None):
        # Deliberately omit payloads: commands and invalid input can be secrets.
        return self.manager.store.put({"id": uuid.uuid4().hex, "kind": "console_audit", "state": "succeeded",
                                       "source": REQUEST_SOURCE.get(), "action": action, "name": name,
                                       "revision": revision, "fields": fields or []})

    def _target(self, value):
        try:
            result = Target.model_validate(value).model_dump(exclude_none=True)
            result["port"] = endpoint_port(result)
            return result
        except (ValueError, TypeError, re.error) as exc:
            raise RemoteError("invalid_target", "Invalid target; use supported fields and credential references") from exc

    def _profile(self, value):
        if not isinstance(value, dict):
            raise RemoteError("invalid_profile", "An interactive profile must be an object")
        result = self.config.profile(value)
        if isinstance(result.get("timeout"), bool):
            raise RemoteError("invalid_profile", "Profile timeout must be a number, not a boolean")
        for field in ("enter", "exit"):
            if len(result.get(field, "")) > 65536 or "\x00" in result.get(field, ""):
                raise RemoteError("invalid_profile", "Profile input is too large or contains NUL")
        for field in ("prompt", "exit_prompt"):
            if field in result:
                if len(result[field]) > 2048:
                    raise RemoteError("invalid_profile", "Profile patterns must contain at most 2048 characters")
                try:
                    re.compile(result[field])
                except re.error as exc:
                    raise RemoteError("invalid_profile", "Invalid profile prompt expression") from exc
        return copy.deepcopy(result)

    def _document(self, value):
        if not isinstance(value, dict) or set(value) - _DOCUMENT_FIELDS:
            raise RemoteError("invalid_config", "Configuration contains unsupported top-level fields")
        try:
            if len(json.dumps(value, allow_nan=False).encode()) > 2 * 1024 * 1024:
                raise ValueError("oversize")
        except (ValueError, TypeError) as exc:
            raise RemoteError("invalid_config", "Configuration must be finite JSON of at most 2 MiB") from exc
        result = copy.deepcopy(value)
        for section in ("targets", "profiles", "operation_templates"):
            entries = result.get(section, {})
            if not isinstance(entries, dict) or len(entries) > 1000:
                raise RemoteError("invalid_config", "Configuration sections must be objects of at most 1000 entries")
            for name in entries:
                _name(name)
            if section == "targets":
                result[section] = {name: self._target(cfg) for name, cfg in entries.items()}
            elif section == "profiles":
                result[section] = {name: self._profile(cfg) for name, cfg in entries.items()}
            elif section in self.config.extra_validators:
                validated = self.config.extra_validators[section](entries)
                result[section] = validated if validated is not None else entries
            elif section in result:
                if any(not isinstance(item, dict) for item in entries.values()):
                    raise RemoteError("invalid_config", "Operation templates must be JSON objects")
        try:
            if "settings" in result:
                result["settings"] = ConsoleSettings.model_validate(result["settings"]).model_dump()
        except (ValueError, TypeError) as exc:
            raise RemoteError("invalid_settings", "Unsupported or invalid console settings") from exc
        if "testing" in result:
            from .testing_models import validate_config
            result["testing"] = validate_config(result["testing"], self.manager, settings=result)
        return result

    def _transaction(self, action, transform, expected_revision, dry_run=True, *, name=None,
                     on_commit=None, before_write=None, title=None):
        if not isinstance(expected_revision, str) or not expected_revision or type(dry_run) is not bool:
            raise RemoteError("invalid_argument", "An exact configuration revision and boolean dry_run are required")
        with self.config.lock:
            before = self.config.read()
            revision = self.config._revision(before)
            if revision != expected_revision:
                raise RemoteError("config_conflict", "Configuration changed; refresh and review the new differences", {"revision": revision})
            candidate = transform(copy.deepcopy(before))
            lifecycle = getattr(self.manager, "lifecycle", None)
            if lifecycle:
                candidate = lifecycle.prepare_document(before, candidate)
            after = self._document(candidate)
            # Validate the entire document, but don't rewrite unrelated devices.
            # Even 15 -> 15.0 changes the fingerprint of an already open terminal.
            targets_before, targets_after = before.get("targets", {}), after.get("targets", {})
            if action in {"target.save", "target.patch"} and name in targets_after:
                retain_host_keys(self.config.home, targets_before.get(name), targets_after[name],
                                 retain_missing=action == "target.save")
            for key in targets_before.keys() & targets_after.keys():
                if targets_before[key] == candidate["targets"][key] or targets_before[key] == targets_after[key]:
                    targets_after[key] = targets_before[key]
            testing = getattr(self.manager, "testing", None)
            if testing:
                if lifecycle:
                    lifecycle.guard_testing_configuration(before, after)
                else:
                    testing.guard_config_change(before, after)
            for target_name in set(targets_before) | set(targets_after):
                self.manager.lifecycle.guard_mutation(
                    target_name, targets_before.get(target_name), targets_after.get(target_name),
                )
            differences = _diff(before, after)
            result = {"revision": revision, "dry_run": dry_run, "diff": differences, "config": after}
            if name is not None:
                result["name"] = name
            if action in {"target.save", "target.patch"} and name in targets_before:
                result["changed_channels"] = changed_channels(targets_before[name], targets_after[name])
            if differences and not dry_run:
                backup_dir = self.config.home / "config-backups"
                backup_dir.mkdir(mode=0o700, exist_ok=True)
                backup = backup_dir / f"{revision[:16]}-{uuid.uuid4().hex[:8]}.json"
                atomic_json(backup, before)
                removed_cleanups = self.config.prepare_removals(before, after)
                rollback = before_write() if before_write else None
                try:
                    atomic_json(self.config.path, after)
                except BaseException as exc:
                    if rollback:
                        rollback()
                    if removed_cleanups and isinstance(exc, Exception):
                        raise self.config.removal_write_error(removed_cleanups) from exc
                    raise
                if lifecycle:
                    lifecycle.committed_document(before, after, titles={name: title} if title else None)
                self.config.complete_removals(removed_cleanups)
                if removed_cleanups:
                    result["removed_target_cleanup"] = removed_cleanups
                result.update(revision=self.config._revision(after), backup_path=str(backup))
            elif not dry_run and before_write:
                before_write()
            # The post-commit hook only updates validated in-memory values.
            # Persistent credentials are committed before publishing their
            # immutable references, with rollback if the config write fails.
            if not dry_run and on_commit:
                on_commit()
            if differences and not dry_run:
                self._apply_settings(after.get("settings", {}))
                self._audit(action, name=name, revision=result["revision"], fields=[item["field"] for item in differences])
            if action in {"target.save", "target.patch", "target.create"} and not dry_run:
                result.update(self.manager.target_check_binding(name))
                self.manager.lifecycle.names.annotate([result])
            return result

    def _store_credential(self, name, value):
        result = self.vault.set(name, value)
        self._register_secret(value)
        return result

    def _register_secret(self, value):
        for session in self.manager.sessions.values():
            session.redactor.add(value)
            terminal_secrets = getattr(session.terminal, "_secrets", None)
            if terminal_secrets is not None:
                terminal_secrets.append(value)

    async def save_target(self, params, *, credential_endpoints=None, before_credentials=None,
                          credentials_committed=None, credentials_aborted=None):
        """Review a device and atomically publish its credential references."""
        mode = params.get("mode")
        title = display_name(params.get("name")) if mode == "create" else None
        name = script_name(title) if title else _name(params.get("name"))
        if not isinstance(mode, str) or mode not in {"create", "replace"}:
            raise RemoteError("invalid_argument", "Device save mode must be create or replace")
        config = params.get("config")
        if not isinstance(config, dict):
            raise RemoteError("invalid_target", "A complete target configuration is required")
        config = copy.deepcopy(config)
        remember = params.get("remember_password", False)
        if type(remember) is not bool:
            raise RemoteError("invalid_argument", "remember_password must be a boolean")
        connection_passwords = params.get("connection_passwords", {})
        if not isinstance(connection_passwords, dict) or set(connection_passwords).difference(CONNECTION_ENDPOINTS):
            raise RemoteError("invalid_argument", "Connection passwords require a jump, transfer or transfer.jump endpoint")
        provided = dict(connection_passwords)
        if "password" in params:
            provided["target"] = params["password"]
        for endpoint, value in provided.items():
            self.vault.validate_value(value)
            if endpoint != "target" and not password_config(config, endpoint):
                raise RemoteError("invalid_target", "A connection password requires its configured endpoint")

        pending = []
        prefix = "device-" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:24]
        for endpoint in ("target", *CONNECTION_ENDPOINTS):
            if credential_endpoints is not None and endpoint not in credential_endpoints:
                continue
            cfg = config if endpoint == "target" else password_config(config, endpoint)
            if not isinstance(cfg, dict):
                continue
            old_ref = cfg.get("password_ref")
            secret_name = prefix + ("" if endpoint == "target" else "-" + endpoint) + "-password"
            item = {"name": secret_name}
            if endpoint in provided:
                item["value"] = provided[endpoint]
            elif remember and not provided and isinstance(old_ref, str) and old_ref.startswith("memory:"):
                # Entering one password never approves persisting another account.
                # Available legacy passwords can be remembered without asking
                # the developer to type them again. Missing values stay missing.
                from .credentials import reference_readiness
                if not reference_readiness(old_ref)["available"]:
                    continue
                item["reference"] = old_ref
            else:
                continue
            pending.append({"endpoint": endpoint, "item": item, "old_reference": old_ref,
                            "old_environment": cfg.get("password_env")})

        promoting = bool(remember and pending and not provided)
        revision = params.get("expected_revision")

        def check_review():
            if not promoting:
                return None
            review = self.vault.review_revision(revision)
            if params.get("dry_run", True) is False and params.get("expected_credential_revision") != review:
                raise RemoteError("config_conflict", "Review the temporary passwords again and pass the preview's credential_revision")
            return review

        review = check_review()
        batch = self.vault.prepare_batch([entry["item"] for entry in pending]) if remember and pending else None
        for entry in pending:
            endpoint, item = entry["endpoint"], entry["item"]
            cfg = config if endpoint == "target" else password_config(config, endpoint)
            reference = batch.references[item["name"]] if batch else self.vault.reference(item["name"])
            cfg["password_ref"] = reference
            if endpoint == "transfer":
                cfg["password_env"] = None
            else:
                cfg.pop("password_env", None)
            transfer = config.get("transfer")
            if endpoint == "target" and isinstance(transfer, dict) and transfer.get("password_env"):
                # An explicit transfer environment source must not inherit the
                # new primary vault reference alongside its own password.
                transfer.setdefault("password_ref", None)
            # A shared old reference may become different passwords for the
            # terminal and file endpoint. Only rewrite this endpoint's own
            # login inputs; never recurse into another endpoint's configuration.
            old_references = {entry["old_reference"]} if entry["old_reference"] else set()
            if endpoint == "target":
                old_references.add("__device_password__")
            login_steps = cfg.get("login_steps", [])
            login_flow = cfg.get("login_flow")
            inputs = list(login_steps) if isinstance(login_steps, list) else []
            if isinstance(login_flow, dict) and isinstance(login_flow.get("steps"), list):
                inputs.extend(login_flow["steps"])
            for node in inputs:
                if not isinstance(node, dict) or sum(key in node for key in ("send", "send_env", "send_ref")) != 1:
                    continue  # Normal configuration validation rejects invalid inputs.
                if isinstance(node.get("send_ref"), str) and node["send_ref"] in old_references:
                    node["send_ref"] = reference
                elif entry["old_environment"] and node.get("send_env") == entry["old_environment"]:
                    node.pop("send_env")
                    node["send_ref"] = reference

        reviewed = {}

        def transform(document):
            entries = document.setdefault("targets", {})
            if mode == "create" and name in entries:
                raise RemoteError("target_exists", "This name already exists; choose another name")
            if title:
                self.manager.lifecycle.names.check_title(name, title)
            if mode == "replace" and name not in entries:
                raise RemoteError("target_not_found", "Unknown configuration name")
            if mode == "replace":
                reviewed.update(self.manager.target_check_binding(
                    name, params.get("expected_target_generation"), params.get("expected_target_config_fingerprint")))
            entries[name] = config
            return document

        prepared = None
        if batch and params.get("dry_run", True) is False:
            status = self.vault.status()
            if not status["configured"] and status.get("automatic_unlock"):
                self._transaction("target.save", transform, params.get("expected_revision"), True, name=name)
                preparation = asyncio.create_task(asyncio.to_thread(self.vault.prepare_setup))
                try:
                    prepared = await asyncio.shield(preparation)
                except asyncio.CancelledError:
                    prepared = await preparation
                    await asyncio.to_thread(self.vault.discard_unused_setup, prepared)
                    raise

        def persist_passwords():
            # Vault initialization can yield to a credential change with the same reference.
            check_review()
            if before_credentials:
                before_credentials(batch.references[pending[0]["item"]["name"]])
            try:
                if prepared:
                    self.vault.finish_setup(prepared)
                self.vault.commit_batch(batch)
            except Exception:
                if credentials_aborted:
                    credentials_aborted()
                raise

            def rollback():
                self.vault.rollback_batch(batch)
                if credentials_aborted:
                    credentials_aborted()

            return rollback

        def activate_passwords():
            from .credentials import resolve_reference
            for entry in pending:
                item = entry["item"]
                if batch:
                    self._register_secret(resolve_reference(batch.references[item["name"]]))
                else:
                    self._store_credential(item["name"], item["value"])
            if getattr(self.manager, "monitoring", None):
                self.manager.monitoring.repair_target(name, {entry["endpoint"] for entry in pending})

        try:
            result = self._transaction("target.save", transform, params.get("expected_revision"),
                                       params.get("dry_run", True), name=name,
                                       before_write=persist_passwords if batch else None,
                                       on_commit=activate_passwords if pending else None, title=title)
            if credentials_committed:
                credentials_committed(result["revision"])
        finally:
            if prepared and prepared[1]["kind"] == "secret_service":
                await asyncio.to_thread(self.vault.discard_unused_setup, prepared)
        if result["dry_run"]:
            result.update(reviewed)
            if promoting:
                result["credential_revision"] = review
        if result["dry_run"] and title and title != name:
            result["display_name"] = title
        result["config"] = result["config"]["targets"][name]
        result["file_endpoint"] = file_endpoint(result["config"])
        result["password_updated"] = bool(pending) and not result["dry_run"]
        if result["password_updated"] and not result["diff"]:
            self._audit("target.save", name=name, revision=result["revision"],
                        fields=[("" if entry["endpoint"] == "target" else entry["endpoint"] + ".") + "password_ref"
                                for entry in pending])
        if pending:
            result["credential_storage"] = "persistent" if remember else "memory"
            result["credential_expires"] = None if remember else "manager_restart"
        result["vault"] = self.vault.status()
        return result

    async def enroll(self, connection):
        """One-step local addition. No network access, implicit replace or session creation."""
        parsed = await asyncio.to_thread(preview_connection, connection)
        config = self._target(parsed["config"])
        with self.config.lock:
            document = self.config.read()
            targets = document.get("targets", {})
            matches = [name for name, value in targets.items()
                       if same_connection(value, config, home=self.config.home, name=name)]
            if parsed["name"] in matches:
                matches = [parsed["name"]]
            if len(matches) > 1:
                raise RemoteError("ambiguous_target", "有多条连接使用这个地址和账号，请从设备列表选择。",
                                  {"candidates": matches})
            if matches:
                name = matches[0]
                binding = self.manager.target_check_binding(name)
                result = {"name": name, "created": False, **binding}
                self.manager.lifecycle.names.annotate([result])
                return result
            titles = set(self.manager.lifecycle.names.labels().values())
            occupied = {key.casefold() for key in titles.union(targets)}
            name = parsed["name"]
            suffix = 1
            while name.casefold() in occupied:
                suffix += 1
                name = f"{parsed['name'][:72]}-{suffix}"
            revision = self.config._revision(document)
        saved = await self.save_target({"name": name, "mode": "create", "config": config,
                                        "expected_revision": revision, "dry_run": False})
        return {"name": name, "created": True, "target_generation": saved["target_generation"],
                "target_config_fingerprint": saved["target_config_fingerprint"]}

    async def save_password(self, params):
        """Update only the chosen login. Do not migrate unrelated temporary passwords."""
        name = _name(params.get("name"))
        endpoint = params.get("endpoint", "login")
        if endpoint not in PASSWORD_ENDPOINTS:
            raise RemoteError("invalid_endpoint", "Choose login, jump, transfer or transfer.jump")
        with self.config.lock:
            config = self.config.snapshot(name)["config"]
            binding = self.manager.target_check_binding(name, params.get("expected_target_generation"),
                                                        params.get("expected_target_config_fingerprint"))
        if endpoint != "login" and (not password_config(config, endpoint) or "password" not in params):
            raise RemoteError("endpoint_not_configured", "Select a configured endpoint and enter its password")
        if "password" not in params:
            if not params.get("remember_password"):
                raise RemoteError("invalid_credential", "Enter a new password or remember an available temporary password")
            require_temporary_login(config)
        values = {key: params[key] for key in ("password", "remember_password", "expected_revision",
                                               "expected_credential_revision", "dry_run") if key in params}
        if endpoint != "login":
            values["connection_passwords"] = {endpoint: values.pop("password")}
        values.update(expected_target_generation=binding["target_generation"],
                      expected_target_config_fingerprint=binding["target_config_fingerprint"])
        result = await self.save_target({**values, "name": name, "mode": "replace", "config": config},
                                        credential_endpoints={"target" if endpoint == "login" else endpoint})
        if result.get("dry_run"):
            result.update(binding)
        return result

    def get_target(self, name):
        with self.config.lock:
            settings = self.config.read()
            value = self.config.snapshot_from(settings, _name(name))
            value.update(self.manager.workflows.device_choices(settings, only=name)[name])
            value["has_runnable_tests"] = "test" in value["workflow_actions"]
            value.update(self.manager.target_check_binding(name))
            value["credential_revision"] = self.vault.review_revision(value["revision"])
            self.manager.lifecycle.names.annotate([value])
        value.update(_account_summary(value["config"]))
        value.update(cached_observations(self.manager, name, value["target_generation"], value["target_config_fingerprint"]))
        return value

    def backups(self):
        directory = self.config.home / "config-backups"
        return [{"name": item.name, "created_at": item.stat().st_mtime, "bytes": item.stat().st_size}
                for item in sorted(directory.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:200]
                if item.is_file() and not item.is_symlink()]

    def _credentials(self, targets):
        credentials = {entry["reference"]: {**entry, "used_by": []} for entry in self.vault.list()}
        for target in targets:
            for reference in target["authentication"]["references"]:
                if reference.get("storage") not in {"memory", "persistent"}:
                    continue
                ref = reference["reference"]
                item = credentials.setdefault(ref, {**reference, "name": ref, "used_by": []})
                usage = {"target": target["name"], "field": reference["field"]}
                if usage not in item["used_by"]:
                    item["used_by"].append(usage)
        for item in credentials.values():
            item["retained"] = item.get("storage") == "persistent" and not item["used_by"]
            if item["used_by"]:
                item["display_name"] = "、".join(dict.fromkeys(use["target"] for use in item["used_by"]))
        return {"credentials": list(credentials.values()), "vault": self.vault.status()}

    def _settings(self, value):
        settings = self._apply_settings(value.get("settings", {}))
        effective = {"local_log_max_bytes": settings["local_log_max_bytes"], "log_limit_source": "settings"}
        if "RMG_MAX_LOG_BYTES" in os.environ:
            try:
                effective.update(local_log_max_bytes=max(4, int(os.environ["RMG_MAX_LOG_BYTES"])),
                                 log_limit_source="RMG_MAX_LOG_BYTES")
            except ValueError:
                effective.update(local_log_max_bytes=None, log_limit_source="invalid_RMG_MAX_LOG_BYTES")
        return {"revision": self.config._revision(value), "settings": settings, "settings_effective": effective}

    async def state(self):
        from .diagnostics import local_doctor
        with self.config.lock:
            value = self.config.read()
            targets = []
            choices = self.manager.workflows.device_choices(value)
            for name, cfg in value.get("targets", {}).items():
                try:
                    binding = self.manager.target_check_binding(name)
                except RemoteError:
                    binding = {}
                requirements = self.device_packages.requirements_for(binding.get("target_generation"), cfg)
                targets.append({"name": name, "config": cfg, **_account_summary(cfg), **binding,
                                **(choices[name] if binding else {"workflow_actions": [], "runnable_tests": [],
                                                                "binding_state": "unavailable", "password_endpoints": []}),
                                "has_runnable_tests": bool(binding and choices[name]["runnable_tests"]),
                                **({"import_requirements": requirements} if requirements else {})})
            self.manager.lifecycle.names.annotate(targets)
            self.manager.lifecycle.annotate_file_positions(targets)
            device_groups = self.device_groups.snapshot({
                target["name"]: target["target_generation"] for target in targets if "target_generation" in target})
        settings = self._settings(value)
        return {**settings, "credential_revision": self.vault.review_revision(settings["revision"]),
                **self._credentials(targets),
                "targets": targets, "device_groups": device_groups,
                "profiles": [{"name": name, "config": cfg} for name, cfg in value.get("profiles", {}).items()],
                "paths": {"home": str(self.config.home), "config": str(self.config.path),
                          "backups": str(self.config.home / "config-backups"), "logs": str(self.manager.store.logs_dir)},
                "diagnostics": await local_doctor(self.config.home),
                "backups": self.backups(), "remote_checked": False}

    async def call(self, action, params=None):
        params = params or {}
        if not isinstance(params, dict):
            raise RemoteError("invalid_argument", "Administration parameters must be an object")
        if action == "state":
            return await self.state()
        if action == "settings.get":
            return self._settings(self.config.read())
        if action == "credential.list":
            value = self.config.read()
            targets = ({"name": name, "authentication": authentication(cfg)}
                       for name, cfg in value.get("targets", {}).items())
            return {"revision": self.vault.review_revision(self.config._revision(value)), **self._credentials(targets)}
        if action in GROUP_FIELDS:
            return self.device_groups.call(action, params)
        if action == "target.get":
            return self.get_target(params.get("name"))
        if action == "target.rename":
            result = self.manager.lifecycle.names.rename(_name(params.get("name")), params)
            if result["changed"]:
                self._audit(action, name=result["name"], fields=["display_name"])
            return result
        if action == "target.ssh-preview":
            return await asyncio.to_thread(preview_connection, params["connection"]) if params.get("connection") is not None else await asyncio.to_thread(preview_ssh)
        if action == "target.enroll":
            return await self.enroll(params.get("connection"))
        if action == "target.save":
            return await self.save_target(params)
        if action == "target.password.save":
            return await self.save_password(params)
        if action in {"vault.setup", "vault.unlock", "vault.lock"}:
            if action == "vault.lock":
                result = self.vault.lock()
            else:
                method = self.vault.setup if action == "vault.setup" else self.vault.unlock
                result = await asyncio.to_thread(method, params.get("passphrase"))
                if getattr(self.manager, "monitoring", None):
                    self.manager.monitoring.credentials_changed("vault:" + self.vault.scope + ":")
            self._audit(action)
            return result
        if action == "target.delete":
            return await self.manager.lifecycle.delete(params)
        if action == "profile.get":
            with self.config.lock:
                data = self.config.read()
                name = _name(params.get("name"))
                if name not in data.get("profiles", {}):
                    raise RemoteError("profile_not_found", "Unknown interactive profile")
                return {"name": name, "revision": self.config._revision(data), "config": data["profiles"][name]}
        if action in {f"{kind}.{verb}" for kind in ("target", "profile") for verb in ("create", "patch", "delete")}:
            kind, verb = action.split(".")
            section = "targets" if kind == "target" else "profiles"
            name = _name(params.get("name"))
            expected_generation = None
            if action == "target.patch" and "expected_target_generation" in params:
                expected_generation = params["expected_target_generation"]
                if not isinstance(expected_generation, str) or not expected_generation:
                    raise RemoteError("invalid_argument", "Expected target generation must be a non-empty string")
            def transform(document):
                if expected_generation is not None:
                    # _transaction holds config.lock through this check and the
                    # commit. Revision alone cannot detect delete/recreate of
                    # an identically configured device under the same name.
                    self.manager.lifecycle.require(name, expected_generation)
                entries = document.setdefault(section, {})
                if verb == "create":
                    if name in entries:
                        raise RemoteError(f"{kind}_exists", "This name already exists; choose another name")
                    entries[name] = params.get("config")
                else:
                    if name not in entries:
                        raise RemoteError(f"{kind}_not_found", "Unknown configuration name")
                    if verb == "delete":
                        del entries[name]
                    else:
                        if not isinstance(params.get("patch"), dict):
                            raise RemoteError("invalid_argument", "A JSON merge patch object is required")
                        entries[name] = _merge(entries[name], params["patch"])
                return document
            result = self._transaction(action, transform, params.get("expected_revision"), params.get("dry_run", True), name=name)
            result["config"] = result["config"].get(section, {}).get(name)
            return result
        if action == "settings.patch":
            patch = params.get("patch")
            if not isinstance(patch, dict):
                raise RemoteError("invalid_settings", "A settings merge patch is required")
            result = self._transaction(action, lambda doc: {**doc, "settings": _merge(doc.get("settings", {}), patch)},
                                       params.get("expected_revision"), params.get("dry_run", True))
            result["config"] = {"settings": result["config"]["settings"]}
            return result
        if action == "credential.set":
            result = self._store_credential(params.get("name"), params.get("value"))
            if getattr(self.manager, "monitoring", None):
                self.manager.monitoring.credentials_changed(result["reference"])
            self._audit(action, name=result["name"])
            return result
        if action == "credential.delete":
            with self.config.lock:
                result = self.vault.delete_reviewed(
                    params.get("name"), config_revision=self.config._revision(self.config.read()),
                    expected_revision=params.get("expected_revision"), confirmed=params.get("confirmed"),
                )
            self._audit(action, name=result.get("name"))
            return result
        if action == "config.export":
            return {"format": 1, "config": self._document(self.config.read()), "includes_credentials": False}
        if action == "config.backups":
            return {"backups": self.backups()}
        if action in {"config.import", "config.restore"}:
            if action == "config.restore":
                name = params.get("backup")
                if not isinstance(name, str) or not re.fullmatch(r"[0-9a-f]{16}-[0-9a-f]{8}\.json", name):
                    raise RemoteError("invalid_backup", "Select a listed configuration backup")
                path = self.config.home / "config-backups" / name
                if path.is_symlink() or not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
                    raise RemoteError("invalid_backup", "The configuration backup is unavailable")
                try:
                    value = json.loads(path.read_text(encoding="utf-8"))
                except (ValueError, OSError) as exc:
                    raise RemoteError("invalid_backup", "The backup could not be read") from exc
            else:
                value = params.get("config")
                if isinstance(value, dict) and "format" in value:
                    if value.get("format") != 1 or set(value) - {"format", "config", "includes_credentials"}:
                        raise RemoteError("invalid_config", "Unsupported export format")
                    value = value.get("config")
            value = self._document(value)
            return self._transaction(action, lambda _: value, params.get("expected_revision"), params.get("dry_run", True))
        if action == "hostkey.probe":
            return await self.probe_hostkey(**params)
        if action == "hostkey.trust":
            return self.trust_hostkey(**params)
        raise RemoteError("unknown_method", "Unknown administration action")

    def _endpoint(self, name, route):
        cfg = self.config.target(name)
        if route not in {"target", "jump", "transfer", "transfer.jump"}:
            raise RemoteError("invalid_argument", "Choose target, jump, transfer or transfer.jump")
        if route.startswith("transfer"):
            from .transports import _transfer_target
            cfg = _transfer_target(cfg)
        if route.endswith("jump"):
            cfg = cfg.get("jump")
        if not cfg or cfg.get("protocol", "ssh") != "ssh":
            raise RemoteError("unsupported", "This route has no SSH endpoint")
        return self._target(cfg)

    @track_remote("hostkey.probe", argument="name")
    async def probe_hostkey(self, name, route="target", expected_target_generation=None,
                            expected_target_config_fingerprint=None):
        """Fetch an untrusted public key without authenticating to the endpoint."""
        from .connection_routes import proxy_socket, tcp_socket
        from .transport_errors import transport_error
        from .transports import _close_ssh, connect_ssh
        name = _name(name)
        with self.config.lock:
            binding = self.manager.target_check_binding(name, expected_target_generation, expected_target_config_fingerprint)
            snapshot = self.config.snapshot(name)
            cfg = self._endpoint(name, route)
            channel = "transfer" if route.startswith("transfer") else "terminal"
            self.device_packages.guard_connection(binding["target_generation"], self.config.target(name), channel=channel)
        jump = sock = provider = None
        try:
            options = {"config": []}
            async with asyncio.timeout(float(cfg.get("connect_timeout", 15))):
                if cfg.get("jump"):
                    jump = await connect_ssh(cfg["jump"], _route="jump")
                    options["tunnel"] = jump
                if cfg.get("transport"):
                    from .extensions.transport import open_route
                    sock, provider = await open_route(self.config.home, cfg)
                    options["sock"] = sock
                if cfg.get("proxy"):
                    sock = await proxy_socket(cfg["proxy"], cfg["host"], cfg.get("port", 22), cfg.get("connect_timeout", 15))
                    options["sock"] = sock
                # Only a direct socket identifies the real target. Match its peer
                # from this handshake, never a separate DNS lookup or relay address.
                peer = ""
                if sock is None and jump is None:
                    sock = await tcp_socket(cfg["host"], cfg.get("port", 22))
                    peer = sock.getpeername()[0]
                    options["sock"] = sock
                key = await asyncssh.get_server_host_key(cfg["host"], cfg.get("port", 22), **options)
            if key is None:
                raise RemoteError("host_key_unavailable", "The endpoint did not present an SSH public key")
            public = key.export_public_key("openssh").decode().strip()
            now = time.time()
            identifier = uuid.uuid4().hex
            known = Path(cfg.get("known_hosts") or Path.home() / ".ssh" / "known_hosts").expanduser()
            old = known.read_bytes() if known.is_file() else b""
            previous = []
            state = "unknown"
            if old:
                try:
                    known_keys = asyncssh.import_known_hosts(old.decode())
                    host, port = cfg["host"], cfg.get("port", 22)
                    matched, _, revoked, *_ = match_host_keys(known_keys, host, peer, port)
                    previous = sorted({item.get_fingerprint("sha256") for item in matched if item not in revoked})
                    if key in revoked:
                        state = "revoked"
                    elif key in matched:
                        state = "verified"
                    elif previous:
                        state = "changed"
                except (ValueError, UnicodeError):
                    raise RemoteError("invalid_known_hosts", "The configured known-hosts file could not be parsed") from None
            result = {"probe_id": identifier, "name": name, "route": route, "host": cfg["host"], **binding,
                      "port": cfg.get("port", 22), "fingerprint": key.get_fingerprint("sha256"), "key": public,
                      "algorithm": key.get_algorithm(), "expires_at": now + 300, "trusted": state == "verified",
                      "identity_state": state,
                      "previous_fingerprints": previous,
                      "revision": snapshot["revision"], "verification": {
                          "verified": "already_verified", "revoked": "blocked_revoked_key",
                      }.get(state, "compare_with_independent_trusted_source")}
            with self.config.lock:
                self.manager.target_check_binding(name, binding["target_generation"], binding["target_config_fingerprint"])
                revision = self.config._revision(self.config.read())
                if snapshot["revision"] != revision:
                    raise RemoteError("config_conflict", "Configuration changed during the key probe; fetch a fresh key",
                                      {"revision": revision})
                self.probes = {pid: value for pid, value in self.probes.items() if value["expires_at"] > now}
                self.probes[identifier] = {**result, "known_hosts": str(known), "previous_digest": hashlib.sha256(old).hexdigest()}
                self._audit("hostkey.probe", name=name, revision=revision)
                return result
        except RemoteError:
            raise
        except (OSError, ValueError, asyncssh.Error, TimeoutError) as exc:
            raise transport_error(exc, "SSH host-key probe", stage="host_key", route=route) from None
        finally:
            if sock:
                sock.close()
            if provider:
                await provider.close()
            if jump:
                await _close_ssh(jump)

    def trust_hostkey(self, probe_id, fingerprint, expected_revision, confirmed=False, replace=False, dry_run=True):
        if confirmed is not True or type(replace) is not bool or type(dry_run) is not bool:
            raise RemoteError("host_key_confirmation_required", "Independently verify the displayed fingerprint and explicitly confirm it")
        probe = self.probes.get(probe_id)
        if not probe or probe["expires_at"] <= time.time():
            raise RemoteError("host_key_probe_expired", "Fetch a fresh host key before confirming trust")
        if not isinstance(fingerprint, str) or fingerprint != probe["fingerprint"]:
            raise RemoteError("host_key_fingerprint_mismatch", "The confirmed fingerprint does not match the probed key")
        with self.config.lock:
            self.manager.target_check_binding(probe["name"], probe["target_generation"], probe["target_config_fingerprint"])
            document = self.config.read()
            revision = self.config._revision(document)
            if revision != expected_revision or revision != probe["revision"]:
                raise RemoteError("config_conflict", "Configuration changed after the key probe; fetch a fresh key", {"revision": revision})
            known = Path(probe["known_hosts"])
            old = known.read_bytes() if known.is_file() else b""
            if hashlib.sha256(old).hexdigest() != probe["previous_digest"]:
                raise RemoteError("host_key_conflict", "The known-hosts file changed; fetch a fresh key")
            if probe["identity_state"] == "revoked":
                raise RemoteError("host_key_revoked", "The offered SSH host key has been revoked")
            if probe["trusted"]:
                return {"revision": revision, "dry_run": dry_run, "diff": [], "name": probe["name"],
                        "fingerprint": fingerprint, "known_hosts": str(known), "replaces_existing_key": False,
                        "trusted": True, **self.manager.target_check_binding(probe["name"])}
            host = probe["host"]
            address = host if probe["port"] == 22 else f"[{host}]:{probe['port']}"
            if any(c in address for c in "\r\n\x00 ,"):
                raise RemoteError("invalid_target", "Host cannot be written to the managed host-key file")
            # A dedicated file avoids modifying unrelated user SSH configuration.
            destination, denied = managed_key_path(self.config.home, probe["name"], probe["route"], host,
                                                    probe["port"], probe["key"], known, old)
            content = f"{address} {probe['key']}\n" + denied
            if destination.exists() and destination.read_bytes() != content.encode():
                raise RemoteError("host_key_conflict", "A managed host-key file was modified; check the local trust source")
            changed_key = bool(probe["previous_fingerprints"] and fingerprint not in probe["previous_fingerprints"])
            if changed_key and not replace:
                raise RemoteError("host_key_changed", "A previously trusted key differs; explicitly confirm replacement", {"fingerprint": probe["fingerprint"]})
            after = copy.deepcopy(document)
            target_cfg = after["targets"][probe["name"]]
            endpoint = target_cfg
            for part in (() if probe["route"] == "target" else probe["route"].split(".")):
                if part == "jump" and part not in endpoint:
                    effective = self._endpoint(probe["name"], "transfer" if probe["route"].startswith("transfer") else "target")
                    endpoint[part] = copy.deepcopy(effective.get("jump", {}))
                endpoint = endpoint.setdefault(part, {})
            endpoint["known_hosts"] = str(destination)
            after = self._document(after)
            differences = _diff(document, after)
            result = {"revision": revision, "dry_run": dry_run, "diff": differences,
                      "name": probe["name"], "fingerprint": fingerprint, "known_hosts": str(destination),
                      "replaces_existing_key": changed_key}
            # Validate resource guards before touching even a local trust file.
            self._transaction("hostkey.trust", lambda _: after, revision, True, name=probe["name"])
            if dry_run:
                return result
            destination.parent.mkdir(mode=0o700, exist_ok=True)
            temp = destination.with_suffix(".tmp")
            with temp.open("w", encoding="utf-8", newline="\n") as stream:
                if os.name != "nt":
                    os.chmod(temp, 0o600)
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            temp.replace(destination)
            # Host-key additions only tighten verification and never redirect jobs.
            committed = self._transaction("hostkey.trust", lambda _: after, revision, False, name=probe["name"])
            result.update(revision=committed["revision"], trusted=True, **self.manager.target_check_binding(probe["name"]))
            if getattr(self.manager, "monitoring", None):
                self.manager.monitoring.repair_target(probe["name"], {probe["route"]}, "trust_required")
            self.probes.pop(probe_id, None)
            self._audit("hostkey.trust", name=probe["name"], revision=result["revision"])
            return result

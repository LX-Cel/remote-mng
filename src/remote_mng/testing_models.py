"""Validated interactive test contracts; commands are application grammar, not shell quoting."""
from __future__ import annotations

import copy
import hashlib
import ipaddress
import json
import math
import re
import string

import regex

from .errors import RemoteError


DEFAULT_SETTINGS = {"max_queue": 100, "archive_max_bytes": 256 * 1024 * 1024,
                    "min_free_bytes": 16 * 1024 * 1024}
NAME = re.compile(r"^[\w.-]{1,80}$")
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
RESERVED = {"run_id", "remote_id"}


def invalid(message):
    raise RemoteError("invalid_test_definition", message)


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def positive(value, name, maximum, minimum=0.01):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not minimum <= value <= maximum:
        invalid(f"{name} must be between {minimum} and {maximum}")
    return value


def template_fields(value):
    try:
        parts = list(string.Formatter().parse(value))
    except (ValueError, TypeError):
        invalid("Invalid command template")
    fields = []
    for _, name, spec, conversion in parts:
        if name is not None:
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) or spec or conversion:
                invalid("Command placeholders must be plain parameter names, without formatting or attribute access")
            fields.append(name)
    return set(fields)


def compile_pattern(pattern, values=None):
    if not isinstance(pattern, str) or not pattern or len(pattern) > 4096:
        invalid("Patterns must contain 1..4096 characters")
    for name, value in (values or {"run_id": "validation_run", "remote_id": "validation_remote"}).items():
        pattern = pattern.replace("{" + name + "}", regex.escape(str(value)))
    try:
        return regex.compile(pattern)
    except regex.error:
        invalid("Invalid regular expression in test definition")


def validate_definition(value):
    if not isinstance(value, dict):
        invalid("Each test definition must be an object")
    allowed = {"description", "allowed_targets", "parameters", "command", "timeout_seconds", "mode",
               "start_pattern", "success_pattern", "failure_pattern", "query_command", "cancel_command",
               "cancel_pattern", "validation", "enabled", "risk", "metrics", "parser_version", "poll_interval_seconds"}
    if set(value) - allowed:
        invalid("Unsupported test definition fields")
    result = copy.deepcopy(value)
    defaults = {"description": "", "parameters": {}, "timeout_seconds": 1800, "mode": "sync",
                "validation": "unverified", "enabled": False, "risk": "low", "metrics": {}, "parser_version": "1",
                "poll_interval_seconds": 5}
    for key, default in defaults.items():
        result.setdefault(key, default)
    if not isinstance(result["description"], str) or len(result["description"]) > 4096:
        invalid("Description is too long")
    if type(result["enabled"]) is not bool or result["mode"] not in {"sync", "async"}:
        invalid("Choose enabled boolean and sync or async mode")
    if result["validation"] not in {"unverified", "simulator", "device"} or result["risk"] not in {"low", "medium", "high"}:
        invalid("Unsupported validation level or risk")
    if not isinstance(result["parser_version"], str) or not NAME.fullmatch(result["parser_version"]):
        invalid("A short parser version is required")
    positive(result["timeout_seconds"], "timeout_seconds", 86400)
    positive(result["poll_interval_seconds"], "poll_interval_seconds", 300, .05)
    targets = result.get("allowed_targets")
    if not isinstance(targets, list) or not targets or len(targets) > 1000 or any(not isinstance(x, str) or not NAME.fullmatch(x) for x in targets):
        invalid("allowed_targets must explicitly name registered test devices")
    parameters = result["parameters"]
    if not isinstance(parameters, dict) or len(parameters) > 64:
        invalid("parameters must be an object with at most 64 fields")
    for name, rule in parameters.items():
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", name) or name in RESERVED:
            invalid("Invalid or reserved parameter name")
        if not isinstance(rule, dict) or set(rule) - {"type", "minimum", "maximum", "enum", "default", "pattern", "description"}:
            invalid("Unsupported parameter schema")
        if rule.get("type") not in {"integer", "number", "string", "boolean"}:
            invalid("Parameter type must be integer, number, string or boolean")
        if "enum" in rule and (not isinstance(rule["enum"], list) or not rule["enum"] or len(rule["enum"]) > 100):
            invalid("enum must contain 1..100 allowed values")
        if rule["type"] == "string" and not rule.get("enum") and not rule.get("pattern"):
            invalid("String parameters require an explicit enum or full-match pattern")
        if rule.get("pattern"):
            compile_pattern(rule["pattern"])
        for key in ("minimum", "maximum"):
            if key in rule and (isinstance(rule[key], bool) or not isinstance(rule[key], (int, float)) or not math.isfinite(rule[key])):
                invalid("Parameter bounds must be finite numbers")
        if rule.get("minimum", -math.inf) > rule.get("maximum", math.inf):
            invalid("minimum exceeds maximum")
        if "default" in rule:
            validate_parameter(name, rule["default"], rule)
    for key in ("command", "query_command", "cancel_command"):
        command = result.get(key)
        if key == "command" or command is not None:
            if not isinstance(command, str) or not command.strip() or len(command.encode("utf-8")) > 3500 or CONTROL.search(command):
                invalid("Commands must be nonempty single lines of at most 3500 UTF-8 bytes")
            fields = template_fields(command)
            allowed_fields = set(parameters) | {"run_id"} | ({"remote_id"} if key != "command" else set())
            if fields - allowed_fields:
                invalid("Command references an undefined parameter")
    for key in ("start_pattern", "success_pattern", "failure_pattern"):
        compile_pattern(result.get(key))
    if result.get("cancel_command") and not result.get("cancel_pattern"):
        invalid("Cancellation requires an explicit device acknowledgement pattern")
    if result.get("cancel_pattern"):
        compile_pattern(result["cancel_pattern"])
    if result["mode"] == "async":
        start = compile_pattern(result["start_pattern"])
        token_results = all("{run_id}" in result[key] for key in ("start_pattern", "success_pattern", "failure_pattern"))
        remote_results = "remote_id" in start.groupindex and all("{remote_id}" in result[key] for key in ("success_pattern", "failure_pattern"))
        if not (token_results or remote_results):
            invalid("Async tests require run_id in start/result patterns or a captured remote_id referenced by both result patterns")
    metrics = result["metrics"]
    if not isinstance(metrics, dict) or len(metrics) > 64:
        invalid("metrics must be an object with at most 64 fields")
    for name, rule in metrics.items():
        if not NAME.fullmatch(name) or not isinstance(rule, dict) or set(rule) - {"pattern", "type"}:
            invalid("Invalid metric definition")
        compiled = compile_pattern(rule.get("pattern"))
        if "value" not in compiled.groupindex or rule.get("type", "string") not in {"string", "integer", "number"}:
            invalid("Metrics need a named value capture and string, integer or number type")
    return result


def validate_parameter(name, value, rule):
    kind = rule["type"]
    good = {"integer": type(value) is int, "number": type(value) in {int, float},
            "string": isinstance(value, str), "boolean": type(value) is bool}[kind]
    if not good or (kind in {"integer", "number"} and not math.isfinite(value)):
        raise RemoteError("invalid_test_parameters", f"Parameter {name} has the wrong type")
    if kind in {"integer", "number"} and not rule.get("minimum", -math.inf) <= value <= rule.get("maximum", math.inf):
        raise RemoteError("invalid_test_parameters", f"Parameter {name} is outside its allowed range")
    if "enum" in rule and value not in rule["enum"]:
        raise RemoteError("invalid_test_parameters", f"Parameter {name} is not an allowed value")
    if isinstance(value, str):
        if len(value.encode("utf-8")) > 512 or CONTROL.search(value):
            raise RemoteError("invalid_test_parameters", f"Parameter {name} contains control characters or is too long")
        if rule.get("pattern"):
            try:
                match = compile_pattern(rule["pattern"]).fullmatch(value, timeout=0.02)
            except TimeoutError:
                match = None
            if not match:
                raise RemoteError("invalid_test_parameters", f"Parameter {name} does not match its allowed syntax")
    return value


def parameter_values(definition, values):
    if not isinstance(values, dict) or set(values) - set(definition["parameters"]):
        raise RemoteError("invalid_test_parameters", "Unexpected test parameters")
    result = {}
    for name, rule in definition["parameters"].items():
        if name not in values and "default" not in rule:
            raise RemoteError("invalid_test_parameters", f"Parameter {name} is required")
        result[name] = validate_parameter(name, values.get(name, rule.get("default")), rule)
    return result


def render_command(template, parameters, run_id, remote_id=None):
    values = {key: ("true" if value else "false") if type(value) is bool else str(value)
              for key, value in parameters.items()}
    values["run_id"] = run_id
    if remote_id is not None:
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", remote_id):
            raise RemoteError("invalid_remote_test_id", "Device task ID cannot safely be used in a command")
        values["remote_id"] = remote_id
    try:
        result = template.format_map(values)
    except KeyError:
        raise RemoteError("test_not_started", "The device has not supplied the required task ID") from None
    if CONTROL.search(result) or len(result.encode("utf-8")) > 3500:
        raise RemoteError("invalid_test_parameters", "Rendered test command is too long or contains control characters")
    return result


def validate_config(document, manager, settings=None):
    if not isinstance(document, dict) or set(document) - {"devices", "definitions", "settings"}:
        invalid("Testing configuration must contain devices, definitions and settings")
    if not isinstance(document.get("settings", {}), dict):
        invalid("settings must be an object")
    result = {"devices": copy.deepcopy(document.get("devices", {})), "definitions": {},
              "settings": {**DEFAULT_SETTINGS, **document.get("settings", {})}}
    if set(result["settings"]) - set(DEFAULT_SETTINGS):
        invalid("Unsupported testing storage or queue settings")
    for key, maximum in (("max_queue", 10000), ("archive_max_bytes", 1024 ** 4), ("min_free_bytes", 1024 ** 4)):
        if type(result["settings"][key]) is not int:
            invalid("Testing limits must be integers")
        positive(result["settings"][key], key, maximum, 1)
    if not isinstance(result["devices"], dict) or len(result["devices"]) > 1000:
        invalid("devices must be a named object")
    for target, value in result["devices"].items():
        if not isinstance(value, dict) or set(value) - {"profile", "resources", "enabled"}:
            invalid("Test device fields are profile, resources and enabled")
        if settings is None:
            manager.config.target(target)
        elif target not in settings.get("targets", {}):
            invalid("Test devices must reference a registered target")
        if not isinstance(value.get("profile"), str):
            invalid("Test devices reference an existing interaction profile")
        profile = manager.config.profile(value["profile"]) if settings is None else settings.get("profiles", {}).get(value["profile"], {})
        if not profile.get("prompt"):
            invalid("Test profiles require an explicit ready prompt")
        value.setdefault("enabled", True)
        value.setdefault("resources", [])
        if type(value["enabled"]) is not bool or not isinstance(value["resources"], list) or len(value["resources"]) > 32:
            invalid("Invalid device enabled flag or resources")
        if any(not isinstance(item, str) or not re.fullmatch(r"[\w.:-]{1,128}", item) for item in value["resources"]):
            invalid("Resource names must be short identifiers")
        value["resources"] = sorted(set(value["resources"]))
    definitions = document.get("definitions", {})
    if not isinstance(definitions, dict) or len(definitions) > 1000:
        invalid("definitions must be a named object")
    for name, definition in definitions.items():
        if not isinstance(name, str) or not NAME.fullmatch(name):
            invalid("Invalid test name")
        parsed = validate_definition(definition)
        if set(parsed["allowed_targets"]) - set(result["devices"]):
            invalid("Every allowed target must have a testing device configuration")
        result["definitions"][name] = parsed
    return result


def runnable_targets(settings, *, only=None):
    """Static candidates, never an authorization to run. Keep the declared allowlist intact."""
    testing = settings.get("testing", {})
    devices = testing.get("devices", {})
    targets = settings.get("targets", {})
    profiles = settings.get("profiles", {})
    ready, simulated = set(), set()
    for name, device in devices.items():
        if only is not None and name != only:
            continue
        config = targets.get(name)
        if not config or not device.get("enabled", True) or not profiles.get(device.get("profile"), {}).get("prompt"):
            continue
        permissions = config.get("allowed_actions")
        if permissions is not None and "session" not in permissions:
            continue
        ready.add(name)
        if is_loopback(config):
            simulated.add(name)
    result = {}
    for name, test in testing.get("definitions", {}).items():
        validation = test.get("validation")
        if not test.get("enabled") or test.get("risk") == "high" or validation not in ("device", "simulator"):
            result[name] = []
            continue
        usable = simulated if validation == "simulator" else ready
        result[name] = list(dict.fromkeys(target for target in test.get("allowed_targets", []) if target in usable))
    return result


def is_loopback(config):
    if config.get("jump") or config.get("proxy") or config.get("transport"):
        return False
    try:
        return ipaddress.ip_address(config.get("host", "")).is_loopback
    except ValueError:
        return False

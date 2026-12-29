"""Portable device definitions with no local credentials or executable login data."""
from __future__ import annotations

import copy
import json
import math
import re

from .config import Target
from .device_groups import _display_name
from .errors import RemoteError
from .transports import _transfer_target


FORMAT = "remote-mng.devices"
VERSION = 1
MAX_PACKAGE_BYTES = 2 * 1024 * 1024
MAX_DEVICES = 1000
ROUTES = frozenset({"target", "jump", "transfer", "transfer.jump"})
REQUIREMENTS = frozenset({"password", "passphrase", "private_key", "ssh_config", "host_key",
                          "proxy_auth", "login_flow", "transfer_endpoint"})
_NAME = re.compile(r"[\w.-]{1,80}\Z")
_ACTION = re.compile(r"[A-Za-z0-9_.:-]{1,64}\Z")
_TEXT_FIELDS = {"host": 512, "username": 256, "encoding": 80, "term_type": 80, "helper_dir": 4096}
_INTEGER_FIELDS = {"port", "cols", "rows", "helper_max_log_bytes", "helper_min_free_bytes"}
_NUMBER_FIELDS = {"connect_timeout", "transfer_timeout"}
_SCALAR_FIELDS = frozenset({*_TEXT_FIELDS, *_INTEGER_FIELDS, *_NUMBER_FIELDS, "protocol", "shell", "allowed_actions"})
_EMPTY_SSH_ARRAYS = {"client_keys": "private_key", "ssh_config": "ssh_config"}
_PROXY_FIELDS = frozenset({"type", "host", "port"})


def _error(message):
    # Details must never echo input or Pydantic errors, which may contain local
    # paths, credential references, or a literal login password.
    return RemoteError("invalid_device_package", message)


def _name(value):
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise _error("A device name must use 1 to 80 letters, digits, dots, underscores, or hyphens")
    return value


def _group(value):
    try:
        return _display_name(value)
    except RemoteError:
        raise _error("A device has an invalid group name") from None


def _valid_text(value, length):
    return isinstance(value, str) and 0 < len(value) <= length and value.isprintable() and bool(value.strip())


def _validate_model(config):
    try:
        return Target.model_validate(config)
    except (ValueError, TypeError, OverflowError, re.error):
        raise _error("A device has invalid connection settings") from None


def _proxy(config):
    if (not isinstance(config, dict) or set(config) != _PROXY_FIELDS
            or config["type"] not in ("http", "socks5")
            or not _valid_text(config["host"], _TEXT_FIELDS["host"])
            or any(ch.isspace() for ch in config["host"])
            or type(config["port"]) is not int or not 1 <= config["port"] <= 65535):
        raise _error("A device has an invalid portable proxy")


def _schema(config, route="target"):
    if not isinstance(config, dict):
        raise _error("A device connection or route must be a JSON object")
    children = {"jump", "proxy", "transfer", "transport"} if route == "target" else {"jump", "proxy"} if route == "transfer" else {"proxy"}
    if set(config) - (_SCALAR_FIELDS | _EMPTY_SSH_ARRAYS.keys() | children):
        raise _error("A device has a field outside the portable connection format")
    for name, value in config.items():
        if route == "transfer" and value is None and name in {"username", "allowed_actions", "jump", "proxy", *_EMPTY_SSH_ARRAYS}:
            # A transfer override can explicitly opt out of an inherited value.
            continue
        if name in _TEXT_FIELDS:
            if not _valid_text(value, _TEXT_FIELDS[name]) or (name == "host" and any(ch.isspace() for ch in value)):
                raise _error("A device has an invalid connection text field")
        elif name in _INTEGER_FIELDS:
            if type(value) is not int:
                raise _error("A device has an invalid connection integer")
        elif name in _NUMBER_FIELDS:
            if type(value) not in (int, float) or not 0 < value <= 86400 or not math.isfinite(value):
                raise _error("A device has an invalid timeout")
        elif name in _EMPTY_SSH_ARRAYS:
            if value != []:
                raise _error("Portable device files cannot contain local SSH paths")
        elif name == "protocol":
            if value not in (("ssh", "telnet") if route == "target" else ("ssh",)):
                raise _error("A device has an invalid route protocol")
        elif name == "shell":
            if value not in ("posix", "auto", "unknown"):
                raise _error("A device has an invalid shell type")
        elif name == "allowed_actions":
            if (not isinstance(value, list) or len(value) > 128
                    or any(not isinstance(item, str) or not _ACTION.fullmatch(item) for item in value)):
                raise _error("A device has invalid action restrictions")
        elif name == "transport":
            from .extensions.contract import route_binding
            if not route_binding(value):
                raise _error("Invalid transport binding")
        elif name == "proxy":
            _proxy(value)
        elif name == "transfer":
            _schema(value, "transfer")
        elif name == "jump":
            _schema(value, "transfer.jump" if route == "transfer" else "jump")
    if route != "transfer" and "host" not in config:
        raise _error("A device or jump connection requires a host")


def _requirements(config, route, required):
    for kind in ("password", "passphrase"):
        if config.get(f"{kind}_env") or config.get(f"{kind}_ref"):
            required.add((route, kind))
    for key, kind in _EMPTY_SSH_ARRAYS.items():
        if config.get(key):
            required.add((route, kind))
    if config.get("known_hosts"):
        required.add((route, "host_key"))
    if config.get("login_steps") or config.get("login_flow"):
        required.add((route, "login_flow"))


def _export_endpoint(config, route, required):
    result = {name: config[name] for name in sorted(_SCALAR_FIELDS)
              if name in config and config[name] is not None}
    for name in _EMPTY_SSH_ARRAYS:
        if config.get(name) == []:
            result[name] = []
    _requirements(config, route, required)
    if config.get("transport"):
        result["transport"] = config["transport"]
    if proxy := config.get("proxy"):
        result["proxy"] = {name: proxy[name] for name in sorted(_PROXY_FIELDS)}
        if any(proxy.get(key) for key in ("username_env", "username_ref", "password_env", "password_ref")):
            required.add((route, "proxy_auth"))
    if jump := config.get("jump"):
        jump_route = "transfer.jump" if route == "transfer" else "jump"
        result["jump"] = _export_endpoint(jump, jump_route, required)
    return result


def _export_transfer(config, result, required):
    if not config.get("transfer"):
        if config.get("protocol", "ssh") == "ssh" and (config.get("login_steps") or config.get("login_flow")):
            required.add(("transfer", "transfer_endpoint"))
        return
    try:
        source = _transfer_target(config)
    except RemoteError:
        required.add(("transfer", "transfer_endpoint"))
        return
    transfer = _export_endpoint(source, "transfer", required)
    # An independent source route removes inherited jump/proxy and uses SSH's
    # default port. Preserve that behavior after dropping the source login flow.
    transfer["port"] = source.get("port") or 22
    transfer["shell"] = source.get("shell") or "posix"
    for key in ("username", "allowed_actions", "jump", "proxy", *_EMPTY_SSH_ARRAYS):
        if key not in transfer and key in result:
            transfer[key] = None
    result["transfer"] = transfer


def _portable_routes(config, route="target"):
    # Empty config lists prevent the receiver's unrelated ~/.ssh/config from
    # changing a reviewed host or route, including independent SFTP and jumps.
    if route != "target" or config.get("protocol", "ssh") == "ssh":
        config["ssh_config"] = []
    if config.get("jump") is not None:
        _portable_routes(config["jump"], "jump")
    if "transfer" in config:
        _portable_routes(config["transfer"], "transfer")


def _canonical(config):
    _schema(config)
    config = copy.deepcopy(config)
    _portable_routes(config)
    target = _validate_model(config)
    if target.transfer and target.protocol == "telnet" and not target.transfer.get("host"):
        raise _error("A Telnet device's independent transfer route requires an explicit SSH host")
    # Use the same normalized defaults as the manager. Preserve explicit transfer
    # null overrides and never round-trip unsafe model fields back into the file.
    normalized = target.model_dump(exclude_none=True)
    result = {name: normalized[name] for name in sorted(_SCALAR_FIELDS | _EMPTY_SSH_ARRAYS.keys()) if name in normalized}
    result["port"] = target.port or (22 if target.protocol == "ssh" else 23)
    for child in ("jump", "proxy", "transfer"):
        if child in config:
            result[child] = config[child]
    return result


def _normalize_row(row):
    if not isinstance(row, dict) or set(row) - {"name", "config", "group", "requirements"} or not {"name", "config", "requirements"} <= row.keys():
        raise _error("A device entry must contain a name, connection settings, and requirements")
    name = _name(row["name"])
    config = _canonical(row["config"])
    requirements = row["requirements"]
    if not isinstance(requirements, list) or len(requirements) > len(ROUTES) * len(REQUIREMENTS):
        raise _error("A device has an invalid list of local setup requirements")
    required = set()
    for item in requirements:
        if (not isinstance(item, dict) or set(item) != {"route", "kind"}
                or not isinstance(item["route"], str) or item["route"] not in ROUTES
                or not isinstance(item["kind"], str) or item["kind"] not in REQUIREMENTS):
            raise _error("A device has an invalid local setup requirement")
        pair = item["route"], item["kind"]
        if pair in required:
            raise _error("A device has a duplicate local setup requirement")
        required.add(pair)
    result = {"name": name, "config": config,
              "requirements": [{"route": route, "kind": kind} for route, kind in sorted(required)]}
    if "group" in row:
        result["group"] = _group(row["group"])
    return result


def export_device(name, config, group=None):
    """Produce one complete portable row without reading or resolving any local material."""
    if not isinstance(config, dict):
        raise _error("A device connection must be a JSON object")
    source = _validate_model(config)
    required = set()
    value = _export_endpoint(config, "target", required)
    value["shell"] = source.shell
    _export_transfer(config, value, required)
    row = {"name": name, "config": value,
           "requirements": [{"route": route, "kind": kind} for route, kind in sorted(required)]}
    if group is not None:
        row["group"] = group
    return _normalize_row(row)


def parse_package(value):
    """Accept only a bounded v1 device-package document and return normalized copies."""
    if (not isinstance(value, dict) or set(value) != {"format", "version", "devices"} or value["format"] != FORMAT
            or type(value["version"]) is not int or value["version"] != VERSION):
        raise _error("Choose a supported remote-mng device package")
    devices = value["devices"]
    if not isinstance(devices, list) or not 0 < len(devices) <= MAX_DEVICES:
        raise _error("A device package must contain between 1 and 1000 devices")
    rows = [_normalize_row(row) for row in devices]
    if len({row["name"] for row in rows}) != len(rows):
        raise _error("The device package contains duplicate device names")
    normalized = {**value, "devices": rows}
    if len(json.dumps(normalized, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > MAX_PACKAGE_BYTES:
        raise _error("The device package is too large")
    return rows


def make_package(entries):
    value = {"format": FORMAT, "version": VERSION, "devices": list(entries)}
    value["devices"] = parse_package(value)
    return value

"""Data-only contracts shared by packaging, discovery and execution."""
from __future__ import annotations

import json
import math
from pathlib import PurePosixPath
import re

from ..errors import RemoteError
from ..redact import public_record
from . import API_VERSION

ID = re.compile(r"[a-z][a-z0-9-]{0,47}")
VERSION = re.compile(r"(?:0|[1-9][0-9]{0,7})(?:\.(?:0|[1-9][0-9]{0,7})){2}")
DIGEST = re.compile("[a-f0-9]{64}")
FIELD = re.compile("[A-Za-z][A-Za-z0-9_]{0,62}")
PERMISSIONS = frozenset({
    "target.read", "session.output.read", "task.read", "settings.read",
    "file.metadata.read", "evidence.read", "transport.open",
})
CONTRIBUTIONS = frozenset({
    "terminal.actions", "device.actions", "task.actions", "workspace.actions",
    "agent.tools", "workflow.steps", "device.adapters", "transport.routes",
})
EVENTS = frozenset({"session.closed", "workflow.finished", "task.sealed"})
RESERVED = re.compile(r"con|prn|aux|nul|(?:com|lpt)[0-9]", re.I)
MAX_MESSAGE = 256 * 1024


def require(condition, message="Invalid extension contract"):
    if not condition:
        raise RemoteError("invalid_extension", message)


def valid_id(value):
    require(isinstance(value, str) and ID.fullmatch(value) and not RESERVED.fullmatch(value),
            "Use a lowercase ID with letters, digits and hyphens")
    return value


def route_binding(value):
    return (isinstance(value, dict) and set(value) == {"action", "sha256"}
            and isinstance(value["action"], str) and value["action"].count(".") == 1
            and all(ID.fullmatch(part) for part in value["action"].split("."))
            and isinstance(value["sha256"], str) and DIGEST.fullmatch(value["sha256"]) is not None)


def filename(name):
    require(isinstance(name, str) and 0 < len(name) <= 180, "Invalid package path")
    for part in name.split("/"):
        require(re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,95}", part)
                and not part.endswith(".") and not RESERVED.fullmatch(part.split(".")[0]),
                "Package paths must be portable relative filenames")
    return PurePosixPath(name).as_posix()


def encode(value, limit=MAX_MESSAGE):
    try:
        data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                          allow_nan=False).encode("utf-8")
    except (RecursionError, ValueError, TypeError, UnicodeError):
        raise RemoteError("invalid_extension", "Expected plain JSON data") from None
    require(len(data) <= limit, "Extension data exceeds its size limit")
    return data


def _pairs(items):
    result = {}
    for key, value in items:
        require(isinstance(key, str) and key not in result and key not in
                {"__proto__", "prototype", "constructor"}, "Duplicate or invalid object key")
        result[key] = value
    return result


def decode(data):
    try:
        value = json.loads(data, object_pairs_hook=_pairs)
    except (ValueError, TypeError, RecursionError):
        raise RemoteError("invalid_extension", "Expected UTF-8 JSON data") from None
    encode(value)
    return value


def document(data):
    """YAML without custom tags, aliases, duplicate keys or implicit objects."""
    import yaml

    class PlainLoader(yaml.SafeLoader):
        def compose_node(self, parent, index):
            if self.check_event(yaml.AliasEvent):
                raise RemoteError("invalid_extension", "YAML aliases are unsupported")
            node = super().compose_node(parent, index)
            if node.tag.rsplit(":", 1)[-1] not in {"null", "bool", "int", "float", "str", "seq", "map"}:
                raise RemoteError("invalid_extension", "Unsupported YAML type")
            return node

        def construct_mapping(self, node, deep=False):
            return _pairs(self.construct_pairs(node, deep))

    require(len(data) <= MAX_MESSAGE, "Manifest too large")
    try:
        value = yaml.load(data, Loader=PlainLoader)
    except (yaml.YAMLError, ValueError, TypeError, RecursionError, OverflowError):
        raise RemoteError("invalid_extension", "Invalid manifest. Check YAML and indentation.") from None
    encode(value)
    require(isinstance(value, dict), "Expected a manifest object")
    return value


def keys(obj, allowed, required=()):
    require(isinstance(obj, dict) and set(required) <= obj.keys() <= set(allowed),
            f"Check object fields. Allowed fields are {', '.join(sorted(allowed))}")


def names(values, choices):
    require(isinstance(values, list) and all(isinstance(x, str) and x in choices for x in values)
            and len(values) == len(set(values)), f"Use distinct values from {', '.join(sorted(choices))}")
    return values


def label(text, length=96):
    require(isinstance(text, str) and text.strip() and len(text) <= length and text.isprintable(),
            "Use short, visible text")
    return text


def validate(value, schema, path="input"):
    """A closed JSON Schema subset. No references, regular expressions or executable validators."""
    kind = schema["type"]
    good = {"string": type(value) is str, "boolean": type(value) is bool,
            "integer": type(value) is int, "array": type(value) is list, "object": type(value) is dict,
            "number": type(value) in (int, float)}[kind]
    if good and kind == "object":
        props = schema.get("properties", {})
        good = set(schema.get("required", [])) <= value.keys() <= props.keys()
        if good:
            for key, item in value.items():
                validate(item, props[key], f"{path}.{key}")
    if good and kind == "array":
        good = len(value) <= schema.get("maxItems", 1024)
        if good:
            for item in value:
                validate(item, schema["items"], f"{path}[]")
    if good and kind == "string":
        good = schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", MAX_MESSAGE)
    if good and kind in ("integer", "number"):
        good = schema.get("minimum", -1e100) <= value <= schema.get("maximum", 1e100)
    if good and "enum" in schema:
        good = value in schema["enum"]
    if not good:
        raise RemoteError("invalid_extension_data", f"Check {path} against the declared {kind} schema")


def check_schema(schema, depth=0, *, form=False):
    require(depth <= 6 and isinstance(schema, dict), "Expected a bounded schema")
    kind = schema.get("type")
    fields = {"object": {"properties", "required", "additionalProperties"},
              "string": {"maxLength", "minLength"}, "array": {"items", "maxItems"},
              "boolean": set(), "number": {"minimum", "maximum"}, "integer": {"minimum", "maximum"}}
    require(isinstance(kind, str) and kind in fields and (depth > 0 or kind == "object"),
            "Use a typed object schema")
    require(not (form and depth and kind in {"object", "array"}), "Forms accept scalar fields")
    keys(schema, fields[kind] | {"type", "title", "description", "default", "enum"})
    for name in ("title", "description"):
        if name in schema:
            label(schema[name], 256)
    if kind == "object":
        props = schema.get("properties", {})
        require(isinstance(props, dict) and len(props) <= 48 and public_record(props) == props
                and schema.get("additionalProperties", False) is False, "Declare only public, named properties")
        names(schema.get("required", []), props)
        for field, child in props.items():
            require(FIELD.fullmatch(field), "Invalid schema field name")
            check_schema(child, depth + 1, form=form)
        schema["additionalProperties"] = False
    elif kind == "array":
        check_schema(schema.get("items"), depth + 1)
    for bound in ("maxLength", "minLength", "maxItems"):
        if bound in schema:
            require(type(schema[bound]) is int and 0 <= schema[bound] <= MAX_MESSAGE)
    for bound in ("minimum", "maximum"):
        if bound in schema:
            require(type(schema[bound]) in {int, float} and -1e100 <= schema[bound] <= 1e100
                    and math.isfinite(schema[bound]))
    require(schema.get("minimum", -1e100) <= schema.get("maximum", 1e100)
            and schema.get("minLength", 0) <= schema.get("maxLength", MAX_MESSAGE))
    if "enum" in schema:
        enum = schema["enum"]
        require(kind not in {"object", "array"} and isinstance(enum, list) and 0 < len(enum) <= 100)
        for value in enum:
            validate(value, schema, "enum")
    if "default" in schema:
        validate(schema["default"], schema, "default")


def arguments(data, schema):
    require(isinstance(data, dict), "Expected an input object")
    result = {k: s["default"] for k, s in schema.get("properties", {}).items() if "default" in s}
    result.update(data)
    encode(result)
    validate(result, schema)
    return result


def _view(rows, schema):
    props = schema.get("properties", {})
    require(isinstance(rows, list) and len(rows) <= 20, "Use up to 20 view elements")
    for row in rows:
        keys(row, {"kind", "field", "title", "columns"}, ["kind", "field", "title"])
        label(row["title"])
        require(row["kind"] in ("metric", "text", "code", "badge", "table")
                and isinstance(row["field"], str) and row["field"] in props, "Unknown view or output field")
        spec = props[row["field"]]
        if row["kind"] == "table":
            require(spec["type"] == "array" and spec["items"]["type"] == "object"
                    and row.get("columns"), "Table rows require declared columns")
            names(row["columns"], spec["items"].get("properties", {}))
        else:
            require("columns" not in row and spec["type"] not in ("array", "object"))


def manifest(files):
    spec = document(files["extension.yaml"])
    fields = {"id", "name", "version", "apiVersion", "runtime", "capabilities"}
    keys(spec, fields | {"files", "settings", "description"}, fields)
    valid_id(spec["id"])
    label(spec["name"])
    if "description" in spec:
        label(spec["description"], 256)
    require(isinstance(spec["version"], str) and VERSION.fullmatch(spec["version"]), "Use version x.y.z")
    if type(spec["apiVersion"]) is not int or spec["apiVersion"] != API_VERSION:
        raise RemoteError("extension_incompatible", f"This host supports extension API {API_VERSION}")
    run = spec["runtime"]
    keys(run, {"type", "entry", "language", "timeout", "isolation"}, ["type"])
    kind = run["type"]
    require(kind in ("process", "declarative"), "Unsupported runtime")
    listed = spec.get("files", [])
    require(isinstance(listed, list) and len(listed) < 256)
    expected = ["extension.yaml", *map(filename, listed)]
    if kind == "process":
        entry = filename(run.get("entry"))
        language = run.setdefault("language", {".py": "python", ".js": "node", ".cjs": "node"}.get(
            PurePosixPath(entry).suffix, "native"))
        require(language in ("python", "node", "native"), "Unsupported runtime language")
        expected.append(entry)
    else:
        require(set(run) == {"type"}, "Declarative extensions cannot start programs")
    require(type(run.get("timeout", 30)) is int and 1 <= run.get("timeout", 30) <= 300)
    require(run.get("isolation", "process") in ("process", "sandbox"))
    if "settings" in spec:
        check_schema(spec["settings"], form=True)
    actions = spec["capabilities"]
    require(isinstance(actions, list) and 0 < len(actions) <= 32)
    seen = set()
    for action in actions:
        required = {"id", "title", "input", "output"}
        keys(action, required | {"description", "permissions", "contributions", "events", "view", "result"},
             required)
        key = valid_id(action["id"])
        require(key not in seen, "Duplicate capability ID")
        seen.add(key)
        label(action["title"])
        if "description" in action:
            label(action["description"], 256)
        for name in ("input", "output"):
            if isinstance(action[name], str):
                path = filename(action[name])
                require(path in files, "Missing schema file")
                if path not in expected:
                    expected.append(path)
                action[name] = decode(files[path])
            check_schema(action[name], form=name == "input")
        _view(action.setdefault("view", []), action["output"])
        perms = names(action.setdefault("permissions", []), PERMISSIONS)
        places = names(action.setdefault("contributions", []), CONTRIBUTIONS)
        names(action.setdefault("events", []), EVENTS)
        require(("transport.routes" in places) == ("transport.open" in perms), "Declare transport permission")
        if "device.adapters" in places:
            fields = action["output"].get("properties", {})
            require({"host", "protocol"} <= fields.keys() <= {"host", "protocol", "port", "encoding", "shell"},
                    "Adapters can only propose public endpoint properties")
        if "transport.open" in perms:
            require(places == ["transport.routes"] and perms == ["transport.open"] and not action["events"]
                    and kind == "process", "Use a dedicated transport capability")
        require(("result" in action) == (kind == "declarative"), "Only declarative actions need result mappings")
    require(len(set(p.lower() for p in expected)) == len(expected) and set(expected) == set(files),
            "Package contents must match the declared files exactly")
    return spec

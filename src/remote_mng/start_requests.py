"""A caller-selected ID identifies one direct command, transfer, job or terminal opening."""
import hashlib
import json
import re

from .errors import RemoteError
from .session_identity import request_actor


def validate_relay_bindings(params):
    """Either bind both reviewed peers or let the manager snapshot both at submission."""
    values = [params.get(f"expected_{peer}_{field}")
              for peer in ("source", "target") for field in ("generation", "config_fingerprint")]
    if any(value is not None for value in values) and not all(isinstance(v, str) and v for v in values):
        raise RemoteError("invalid_params", "请同时提供源设备和接收设备的代次及配置指纹。",
                          {"business_input": "not_sent"})


def start_resource_id(request_id):
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", request_id):
        raise RemoteError("invalid_request_id", "Use 1 to 128 ASCII characters for a start request ID")
    return hashlib.sha256(("direct-start\0" + request_id).encode()).hexdigest()[:32]


def get_start_request(store, request_id):
    record = store.get(start_resource_id(request_id))
    if record.get("request_id") != request_id or record["kind"] not in {"exec", "transfer", "session", "job_reference"}:
        raise RemoteError("not_found", "No start request with this ID")
    return record


def parameters_hash(params):
    try:
        encoded = json.dumps(params, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        raise RemoteError("invalid_params", "Start parameters must be valid JSON",
                          {"business_input": "not_sent"}) from exc
    return hashlib.sha256(encoded.encode()).hexdigest()


def start_intent(manager, kind, target, request_id, params, *, actor=None):
    """Check duplicates before any dispatch. New records are committed before yielding."""
    if request_id is None:
        return {}, None
    resource = start_resource_id(request_id)
    digest = parameters_hash(params)
    try:
        old = manager.store.get(resource)
    except RemoteError as exc:
        if exc.code != "not_found":
            raise
        return {"id": resource, "request_id": request_id, "start_parameters_hash": digest}, None
    owner = old.get("created_by") or {}
    actor = actor or request_actor()
    different_agent = (owner.get("kind") == actor["kind"] == "agent" and owner.get("id") != actor["id"])
    if different_agent or (old.get("request_id"), old["kind"], old.get("target"), old.get("start_parameters_hash")) != (
            request_id, kind, target, digest):
        raise RemoteError("request_conflict", "This request ID already identifies another start",
                          {"operation_id": old["id"], "request_id": request_id, "business_input": "not_sent"})
    manager.lifecycle.require(target, old["target_generation"])
    return {}, {**old, "duplicate": True}

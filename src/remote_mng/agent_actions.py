"""Short, recoverable actions shared by the CLI and the small MCP tool set."""
from __future__ import annotations

import asyncio
import math
from pathlib import Path

from . import request_journal
from .errors import RemoteError

TERMINAL = {"succeeded", "failed", "cancelled", "unknown"}


def _seconds(value, limit):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= limit:
        raise RemoteError("invalid_arguments", f"Choose a timeout between 0 and {limit} seconds")
    return value


def compact_session(record):
    """Open and recovery return the same identifiers, never a control token."""
    return {k: v for k, v in record.items() if k in (
        "kind", "id", "target", "state", "shared", "request_id", "duplicate", "disconnect", "error",
        "reason", "control_state")}


def compact(result):
    """Only project known receipts. An unknown result must never look like success."""
    if not isinstance(result, dict) or not result.get("state"):
        raise RemoteError("invalid_receipt", "Read the original request before taking any further action")
    receipt = {k: result[k] for k in ("state", "request_id", "exit_code", "reason", "error", "handoff_wait",
                                         "wait_timed_out") if result.get(k) is not None}
    if result.get("kind") == "transfer":
        if result.get("id"):
            receipt["id"] = result["id"]
        details = result.get("result") or {}
        for k in ("bytes", "verification", "sha256", "protocol", "skipped_files"):
            if k in details and not isinstance(details[k], (dict, list)):
                receipt[k] = details[k]
        if result["state"] not in TERMINAL or result["state"] == "unknown":
            receipt["next"] = "status --transfer"
        if result.get("direction") == "relay" and (result["state"] == "waiting" or result.get("retryable")):
            receipt["next"] = "file status"
        return receipt
    obs = result.get("observation") or {}
    if result.get("sensitive"):
        receipt["sensitive"] = True
    elif "data" in obs:
        receipt["output"] = obs["data"]
    if obs.get("gap") or obs.get("truncated"):
        receipt.update(truncated=bool(obs.get("truncated")), gap=bool(obs.get("gap")),
                       output_range=result.get("output_range"), next_offset=obs.get("next_offset"))
    if result["state"] != "succeeded" or result.get("shell_state") == "lost" or receipt.get("truncated") or receipt.get("gap"):
        receipt["session_id"] = result.get("session_id")
        if result.get("shell_state") == "lost":
            receipt["shell_state"] = "lost"
        if result.get("tracking"):
            receipt["tracking"] = True
        if result["state"] in ("pending", "running", "unknown"):
            receipt["next"] = "status"
    return receipt


async def wait_shared_return(client, session_id: str, seconds: float):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    remaining = seconds
    while True:
        result = await client.call("session.shared.wait-return", {"id": session_id, "wait": min(20, remaining)})
        state = result.get("state") if isinstance(result, dict) else None
        if state not in {"waiting", "ready", "disconnected", "unavailable"} or result.get("session_id") != session_id:
            raise RemoteError("invalid_handoff_result", "The manager did not return a valid receipt for the original terminal",
                              {"session_id": session_id})
        if state != "waiting" or not seconds:
            return result
        remaining = deadline - loop.time()
        if remaining <= 0:
            return {**result, "wait_timed_out": True,
                    "message": "The developer still holds this terminal. Continue waiting on the same session."}


async def shared_handoff_receipt(client, session_id: str, seconds: float):
    try:
        return await wait_shared_return(client, session_id, seconds)
    except RemoteError as exc:
        # An observation failure must not mask the original command's receipt.
        return {"session_id": session_id, "state": "unavailable", "error": exc.as_dict()}


async def run(client, target, command, request_id=None, *, session_id=None, timeout=30,
              sensitive=False, confirm_posix=False, handoff_wait=0):
    _seconds(timeout, 60)
    _seconds(handoff_wait, 600)
    if not client.caller or client.caller["kind"] != "agent":
        raise RemoteError("shared_client_required", "Use one --client-id per Agent conversation",
                          {"business_input": "not_sent"})
    params = dict(target=target, command=command, session_id=session_id, confirm_posix=confirm_posix,
                  timeout=timeout, sensitive=sensitive)
    # Generated IDs are discoverable even if stdout never reaches the caller.
    # An explicitly selected ID already belongs to the caller. Its scope and
    # conflict rules are those of session.shared.run (device + actor + ID).
    if request_id is None:
        request_id = await asyncio.to_thread(request_journal.reserve, client.runtime, "session.shared.run",
                                             params, client.caller)
    try:
        result = await client.call("session.shared.run", {**params, "request_id": request_id})
    except RemoteError as exc:
        details = {**exc.details, "request_id": request_id, "target": target}
        if handoff_wait and exc.code == "developer_control" and details.get("session_id"):
            details["handoff_wait"] = await shared_handoff_receipt(client, details["session_id"], handoff_wait)
        raise RemoteError(exc.code, exc.message, details) from exc
    if handoff_wait and result.get("reason") == "interrupted" and result.get("session_id"):
        wait = await shared_handoff_receipt(client, result["session_id"], handoff_wait)
        result = {**result, "handoff_wait": wait}
    return compact(result)


async def status(client, target, request_id=None, *, transfer=False, wait=0, full=False):
    """Only read the named receipt. Never dispatch the original command."""
    _seconds(wait, 600)
    if request_id is None:
        return await client.call("operation.requests", {"target": target, "limit": 10,
                                                         "kind": "transfer" if transfer else "shell"})
    if transfer:
        result = await client.call("operation.request.get", {"request_id": request_id})
        owner = result.get("created_by") or {}
        if (result.get("target") != target or result.get("kind") != "transfer" or not client.caller or
                any(owner.get(key) != client.caller.get(key) for key in ("kind", "id"))):
            raise RemoteError("not_found", "The reference does not match this device and transfer")
        if wait:
            result = await wait_transfer(client, result, wait)
    else:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait
        while True:
            remaining = max(0, deadline - loop.time())
            try:
                result = await client.call("session.shared.get", {"target": target, "request_id": request_id,
                    **({"wait": min(20, remaining)} if remaining else {})})
            except RemoteError as exc:
                if exc.code != "not_found" or not client.caller:
                    raise
                result = await asyncio.to_thread(request_journal.unconfirmed, client.runtime, request_id)
                if (not result or result["kind"] not in {"shell", "session"} or result["target"] != target
                        or any(result["created_by"][key] != client.caller.get(key) for key in ("kind", "id"))):
                    raise
                if result["kind"] == "session":
                    # Never retry an opening to learn whether it reached the device.
                    opened = await client.call("operation.request.get", {"request_id": request_id})
                    owner = opened.get("created_by") or {}
                    if (opened.get("kind") != "session" or opened.get("target") != target
                            or any(owner.get(k) != client.caller.get(k) for k in ("kind", "id"))):
                        raise
                    return opened if full else compact_session(opened)
                break
            if not (result.get("tracking") or result["state"] in {"pending", "running"}):
                break
            if loop.time() >= deadline:
                if wait:
                    result = {**result, "wait_timed_out": True}
                break
            if not result.get("tracking"):
                await asyncio.sleep(min(0.1, max(0, deadline - loop.time())))
    return result if full else compact(result)


async def wait_transfer(client, result, wait):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait
    while result["state"] in {"pending", "running"}:
        left = deadline - loop.time()
        if left <= 0:
            return {**result, "wait_timed_out": True}
        result = await client.call("operation.wait", {"id": result["id"], "wait": min(left, 20)})
    return result


async def workflow_report(call, run_id, baseline=None, wait=0):
    """Wait only on the submitted run, including when a local response is lost."""
    _seconds(wait, 86400)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait
    while True:
        left = max(0, deadline - loop.time())
        try:
            receipt = await call("workbench.report", {"run_id": run_id, "baseline": baseline,
                                                        **({"wait": min(left, 20)} if left else {})})
        except RemoteError as exc:
            raise RemoteError(exc.code, exc.message, {**exc.details, "run_id": run_id,
                                                       "next": "workflow report"}) from exc
        if not wait or receipt["state"] != "running":
            return receipt
        if loop.time() >= deadline:
            return {**receipt, "wait_timed_out": True}
        if not receipt.get("wait_timed_out"):
            await asyncio.sleep(min(.2, max(0, deadline - loop.time())))


async def workflow_run(call, params, wait=0):
    _seconds(wait, 86400)
    result = await call("workflow.run", params)
    if not wait:
        return result
    return await workflow_report(call, result["id"], wait=wait)


async def transfer(client, target, local_path, remote_path, *, download=False, request_id=None, wait=60):
    _seconds(wait, 3600)
    if not Path(local_path).is_absolute():
        raise RemoteError("invalid_arguments", "Use the absolute local path on the manager's machine")
    result = await client.call("transfer.start", {
        "target": target, "local_path": local_path, "remote_path": remote_path, "protocol": "sftp",
        "direction": "download" if download else "upload", "overwrite": False,
        **({"request_id": request_id} if request_id is not None else {})})
    if wait:
        try:
            result = await wait_transfer(client, result, wait)
        except RemoteError as exc:
            raise RemoteError(exc.code, exc.message, {**exc.details, "id": result["id"],
                                                      "request_id": result.get("request_id"), "next": "status --transfer"}) from exc
    return compact(result)

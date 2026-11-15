"""Validate an RPC invocation before entering code that may dispatch work."""
from contextvars import ContextVar
import inspect

from .errors import RemoteError


# Each invocation gets its own context; a nested RPC or another task cannot
# supply its operation ID to the caller's error receipt.
_RECEIPT = ContextVar("rpc_receipt", default=None)


def remember_operation(record):
    if _RECEIPT.get() is not None:
        details = {"operation_id": record["id"]}
        if record["kind"] == "session":
            details["session_id"] = record["id"]
        if record.get("job_id"):
            details["job_id"] = record["job_id"]
        _RECEIPT.set(details)


async def call_handler(method, handler, params):
    try:
        inspect.signature(handler).bind(**params)
    except TypeError as exc:
        raise RemoteError("invalid_params", f"Invalid parameters for {method}",
                          {"business_input": "not_sent"}) from exc

    scope = _RECEIPT.set({})
    try:
        result = handler(**params)
        return await result if inspect.isawaitable(result) else result
    except RemoteError:
        raise
    except Exception as exc:
        raise RemoteError("dispatch_error", f"Unable to confirm the result of {method}; inspect its original record",
                          {"outcome": "unknown", **_RECEIPT.get()}) from exc
    finally:
        _RECEIPT.reset(scope)

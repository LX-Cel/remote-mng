"""Additional, revocable restrictions on a terminal operation.

A pipe closes independently of a terminal lease. Propagate its restriction
through child tasks (such as a reviewed takeover), never through RPC fields.
The ordinary ownership, generation and device checks still apply.
"""
from contextlib import contextmanager
from contextvars import ContextVar


_channel_check = ContextVar("terminal_channel_check", default=None)


@contextmanager
def restrict_channel(check):
    token = _channel_check.set(check)
    try:
        yield
    finally:
        _channel_check.reset(token)


def check_channel(session_id):
    check = _channel_check.get()
    if check is not None:
        check(session_id)

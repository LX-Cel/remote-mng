"""Shared, data-only constants used before the extension host or manager is loaded."""
import re

API_VERSION = 1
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

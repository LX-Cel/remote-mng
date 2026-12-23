"""Typed, installation-scoped update operations for the full local MCP server."""
from typing import Any

from . import updates
from .errors import RemoteError
from .redact import public_update


async def _authorized(confirmation, action, **parameters):
    if confirmation is not True:
        raise RemoteError("confirmation_required", "更新将结束该安装的全部活动会话，请先获得用户明确授权。")
    return await action(**parameters)


def register(server, home, guard, read_only, mutate):
    async def guarded(call):
        return public_update(await guard(call))

    @server.tool(annotations=read_only)
    async def update_status(update_id: str | None = None) -> dict[str, Any]:
        """Inspect the local installation, or follow one existing worker without starting an update."""
        return await guarded(updates.update_status(home=home, update_id=update_id))

    @server.tool(annotations=mutate)
    async def update_check(channel: str | None = None, tag: str | None = None,
                           repository: str | None = None) -> dict[str, Any]:
        """Check the configured repository, save a reviewable plan and leave sessions untouched."""
        return await guarded(updates.check_update(home=home, channel=channel, tag=tag, repository=repository))

    @server.tool(annotations=mutate)
    async def update_start(plan_id: str, confirm_end_sessions: bool = False) -> dict[str, Any]:
        """Apply a reviewed plan only on explicit user authorization to update and end all active local sessions."""
        return await guarded(_authorized(confirm_end_sessions and bool(plan_id.strip()), updates.start_update,
                                         home=home, plan_id=plan_id))

    @server.tool(annotations=mutate)
    async def update_rollback(version: str | None = None, confirm_end_sessions: bool = False) -> dict[str, Any]:
        """Restore a retained version only on explicit user authorization to roll back and end active sessions."""
        return await guarded(_authorized(confirm_end_sessions, updates.start_update,
                                         home=home, rollback=True, version=version))

    @server.tool(annotations=mutate)
    async def update_recover(update_id: str, confirm_end_sessions: bool = False) -> dict[str, Any]:
        """Recover an interrupted update offline after explicit user approval to end active sessions."""
        return await guarded(_authorized(confirm_end_sessions, updates.recover_update, home=home, update_id=update_id))

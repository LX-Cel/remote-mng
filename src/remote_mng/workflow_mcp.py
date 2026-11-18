"""MCP entry points for the same workflow library and run receipts as rmg workflow."""
from __future__ import annotations

from typing import Any, Literal


def register(server, rpc, read_only, mutate):
    @server.tool(annotations=read_only)
    async def workflow_list(limit: int = 100, offset: int = 0) -> dict[str, Any]:
        """List saved workflow IDs, names and revisions in this manager."""
        return await rpc("workflow.list", {"limit": limit, "offset": offset})

    @server.tool(annotations=read_only)
    async def workflow_get(id: str) -> dict[str, Any]:
        """Review steps, local bindings, required scripts and the current revision."""
        return await rpc("workflow.get", {"id": id})

    @server.tool(annotations=mutate)
    async def workflow_save(definition: dict[str, Any], request_id: str, id: str | None = None,
                            revision: int | None = None) -> dict[str, Any]:
        """Save a portable definition. To edit a workflow, supply its ID and reviewed revision."""
        params = {"definition": definition, "request_id": request_id}
        if id is not None:
            params["id"] = id
        if revision is not None:
            params["revision"] = revision
        return await rpc("workflow.save", params)

    @server.tool(annotations=mutate)
    async def workflow_bind(id: str, revision: int, bindings: dict[str, str],
                            expected_target_generations: dict[str, str] | None = None,
                            request_id: str | None = None) -> dict[str, Any]:
        """Set the receiver's own device aliases and project directories, without running steps."""
        params = {"id": id, "revision": revision, "bindings": bindings}
        if expected_target_generations is not None:
            params["expected_target_generations"] = expected_target_generations
        if request_id is not None:
            params["request_id"] = request_id
        return await rpc("workflow.bind", params)

    @server.tool(annotations=read_only)
    async def workflow_export(id: str, revision: int, scripts: list[str] | None = None,
                              workspace_role: str | None = None) -> dict[str, Any]:
        """Export a definition, optionally including explicitly selected relative script files."""
        return await rpc("workflow.export", {"id": id, "revision": revision, "scripts": scripts or [],
                                             "workspace_role": workspace_role})

    @server.tool(annotations=read_only)
    async def workflow_import_preview(content_b64: str) -> dict[str, Any]:
        """Inspect a base64 JSON or ZIP workflow file, its scripts and SHA-256 without executing it."""
        return await rpc("workflow.import-preview", {"content_b64": content_b64})

    @server.tool(annotations=mutate)
    async def workflow_import(content_b64: str, sha256: str, request_id: str) -> dict[str, Any]:
        """Import the reviewed bytes as an independent unbound copy; the request ID prevents duplicate imports."""
        return await rpc("workflow.import", {"content_b64": content_b64, "sha256": sha256, "request_id": request_id})

    @server.tool(annotations=read_only)
    async def workflow_preflight(id: str, revision: int) -> dict[str, Any]:
        """Validate the bound roles and configured channels. Show the location and file route for each step."""
        return await rpc("workflow.preflight", {"id": id, "revision": revision})

    @server.tool(annotations=mutate)
    async def workflow_run(id: str, revision: int, request_id: str) -> dict[str, Any]:
        """Run the bound workflow once. Save the request ID before submitting and query it after a lost reply."""
        return await rpc("workflow.run", {"id": id, "revision": revision, "request_id": request_id})

    @server.tool(annotations=read_only)
    async def workflow_request_get(id: str, request_id: str) -> dict[str, Any]:
        """Find the original run by workflow and request ID, without dispatching more steps."""
        return await rpc("workflow.request-get", {"id": id, "request_id": request_id})

    @server.tool(annotations=read_only)
    async def workflow_runs(id: str | None = None, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        """List runs started by any caller; filter by workflow ID if desired."""
        params = {"limit": limit, "offset": offset}
        if id is not None:
            params["id"] = id
        return await rpc("workflow.runs", params)

    @server.tool(annotations=read_only)
    async def workflow_status(run_id: str) -> dict[str, Any]:
        """Read a run's original step records, evidence and resource IDs."""
        return await rpc("workflow.status", {"run_id": run_id})

    @server.tool(annotations=mutate)
    async def workflow_approve(run_id: str, step_id: str) -> dict[str, Any]:
        """Record an explicit approval for the named waiting step."""
        return await rpc("workflow.approve", {"run_id": run_id, "step_id": step_id})

    @server.tool(annotations=mutate)
    async def workflow_select_file(run_id: str, step_id: str, path: str, expected_request_id: str) -> dict[str, Any]:
        """Select a reviewed file from the waiting step's candidates. Use its original resource.request_id."""
        return await rpc("workflow.select-file", {"run_id": run_id, "step_id": step_id, "path": path,
                                                 "expected_request_id": expected_request_id})

    @server.tool(annotations=mutate)
    async def workflow_resolve_conflict(run_id: str, step_id: str, expected_request_id: str,
                                        conflict_id: str, decision: Literal["keep", "overwrite"]) -> dict[str, Any]:
        """Apply the user's choice for this exact file. Keep stops the run. Overwrite replaces it once and continues.
        Use the waiting step's resource.request_id and conflict.id. Read workflow_status after a lost reply."""
        return await rpc("workflow.resolve-conflict", {"run_id": run_id, "step_id": step_id,
                         "expected_request_id": expected_request_id, "conflict_id": conflict_id, "decision": decision})

    @server.tool(annotations=mutate)
    async def workflow_retry(run_id: str, step_id: str, expected_request_id: str) -> dict[str, Any]:
        """After explicit authorization, rerun the reviewed failed step and its unstarted suffix in the original run.
        Read retryable_step from workflow_status. Earlier lines of the failed step might already have had effects."""
        return await rpc("workflow.retry", {"run_id": run_id, "step_id": step_id,
                                           "expected_request_id": expected_request_id})

    @server.tool(annotations=mutate)
    async def workflow_stop(run_id: str) -> dict[str, Any]:
        """Stop future dispatch; consult evidence for the status of previously dispatched work."""
        return await rpc("workflow.stop", {"run_id": run_id})

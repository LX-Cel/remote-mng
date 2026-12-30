"""MCP entry points for the same workflow library and run receipts as rmg workflow."""
from __future__ import annotations

from typing import Any, Literal

from . import agent_actions
from .workflows import WORKFLOW_ACTIONS


def register(server, rpc, read_only, mutate, client, guarded):
    @server.tool(annotations=read_only)
    async def workflow_draft(ids: list[str], review_only: bool = False) -> dict[str, Any]:
        """Preview a workflow from successful activity IDs without saving or executing.

        Pass review_only=true to check each record and see why excluded records cannot be reused.
        """
        params: dict[str, Any] = {"ids": ids}
        if review_only:
            params["review_only"] = True
        return await rpc("workbench.draft", params)

    @server.tool(annotations=read_only)
    async def workflow_report(run_id: str, baseline: str | None = None, wait: float = 0) -> dict[str, Any]:
        """Compare this run with a previous one, including device, artifact, version and test evidence."""
        return await guarded(agent_actions.workflow_report(client.call, run_id, baseline, wait))

    def tool(action):
        return server.tool(annotations=read_only if WORKFLOW_ACTIONS[action].read_only else mutate)

    @server.tool(annotations=read_only)
    async def workflow_recent() -> dict[str, Any]:
        """Find recent reusable activities without starting or saving a workflow."""
        return await rpc("workbench.recent", {})

    @tool("delete")
    async def workflow_delete(id: str, revision: int, request_id: str) -> dict[str, Any]:
        """After explicit consent delete this exact workflow and bindings. Keeps run history."""
        return await rpc("workflow.delete", {"id": id, "revision": revision, "request_id": request_id})

    @tool("change-get")
    async def workflow_change_get(request_id: str, scope: Literal["library", "environment", "group"] = "library") -> dict[str, Any]:
        """Find the recorded revision or affected ID after a lost mutation receipt. Never resubmit implicitly."""
        return await rpc("workflow.change-get", {"request_id": request_id, "scope": scope})

    @tool("validate")
    async def workflow_validate(definition: dict[str, Any]) -> dict[str, Any]:
        """Validate a definition and its dependencies without saving, binding or running any steps."""
        return await rpc("workflow.validate", {"definition": definition})

    @tool("list")
    async def workflow_list(limit: int = 100, offset: int = 0, query: str = "", summary: bool = False) -> dict[str, Any]:
        """Find workflows by name, group or device and read their IDs and revisions."""
        return await rpc("workflow.list", {"limit": limit, "offset": offset, "query": query, **({"summary": True} if summary else {})})

    @tool("get")
    async def workflow_get(id: str) -> dict[str, Any]:
        """Review steps, bindings, role_actions, role_tests, required scripts and the current revision."""
        return await rpc("workflow.get", {"id": id})

    @tool("groups")
    async def workflow_groups() -> dict[str, Any]:
        """List local workflow group IDs, names, member counts and the group revision."""
        return await rpc("workflow.groups", {})

    @tool("environments")
    async def workflow_environments(id: str) -> dict[str, Any]:
        """List this workflow's local environments, default selection and environment_revision."""
        return await rpc("workflow.environments", {"id": id})

    @tool("environment-resolve")
    async def workflow_environment_resolve(id: str, revision: int, environment_id: str,
                                           review_only: bool = False) -> dict[str, Any]:
        """Check saved identities and return run_settings for edits. Use the current workflow revision.

        Set review_only=true to inspect stale settings. Only reuse when can_reuse is true,
        after explicit review and a new preflight. This never connects, runs or changes bindings.
        """
        params: dict[str, Any] = {"id": id, "revision": revision, "environment_id": environment_id}
        if review_only:
            params["review_only"] = True
        return await rpc("workflow.environment-resolve", params)

    @tool("environment-save")
    async def workflow_environment_save(id: str, revision: int, environment_revision: int, name: str,
                                        run_settings: dict[str, Any], request_id: str,
                                        make_default: bool = False) -> dict[str, Any]:
        """Save a local copy of reviewed run_settings. It is not exported and does not start a run."""
        return await rpc("workflow.environment-save", {"id": id, "revision": revision, "name": name,
            "environment_revision": environment_revision, "run_settings": run_settings,
            "make_default": make_default, "request_id": request_id})

    @tool("environment-default")
    async def workflow_environment_default(id: str, revision: int, environment_revision: int,
                                           environment_id: str | None, request_id: str) -> dict[str, Any]:
        """Select the console's default environment. Set environment_id to null to clear the selection."""
        return await rpc("workflow.environment-default", {"id": id, "revision": revision,
            "environment_revision": environment_revision, "environment_id": environment_id, "request_id": request_id})

    @tool("environment-delete")
    async def workflow_environment_delete(id: str, revision: int, environment_revision: int,
                                          environment_id: str, request_id: str) -> dict[str, Any]:
        """After user confirmation, permanently remove one local environment. Files and runs are retained."""
        return await rpc("workflow.environment-delete", {"id": id, "revision": revision,
            "environment_revision": environment_revision, "environment_id": environment_id, "request_id": request_id})

    @tool("group-create")
    async def workflow_group_create(name: str, expected_revision: int, request_id: str,
                                    workflow_id: str | None = None) -> dict[str, Any]:
        """Create a local group, optionally moving a saved workflow into it in the same operation."""
        params: dict[str, Any] = {"name": name, "expected_revision": expected_revision, "request_id": request_id}
        if workflow_id is not None:
            params["workflow_id"] = workflow_id
        return await rpc("workflow.group-create", params)

    @tool("group-rename")
    async def workflow_group_rename(group_id: str, name: str, expected_revision: int,
                                    request_id: str) -> dict[str, Any]:
        """Rename a workflow group using the group revision returned by workflow_groups."""
        return await rpc("workflow.group-rename", {"group_id": group_id, "name": name,
                                                  "expected_revision": expected_revision, "request_id": request_id})

    @tool("group-move")
    async def workflow_group_move(workflow_id: str, group_id: str | None, expected_revision: int,
                                  request_id: str) -> dict[str, Any]:
        """Move a workflow into a group, or set group_id to null to return it to Ungrouped."""
        return await rpc("workflow.group-move", {"workflow_id": workflow_id, "group_id": group_id,
                                                "expected_revision": expected_revision, "request_id": request_id})

    @tool("group-dissolve")
    async def workflow_group_dissolve(group_id: str, expected_revision: int, request_id: str) -> dict[str, Any]:
        """Dissolve a group and return its workflows to Ungrouped, keeping their definitions and history."""
        return await rpc("workflow.group-dissolve", {"group_id": group_id, "expected_revision": expected_revision,
                                                    "request_id": request_id})

    @tool("save")
    async def workflow_save(definition: dict[str, Any], request_id: str, id: str | None = None,
                            revision: int | None = None, bindings: dict[str, str] | None = None,
                            expected_target_generations: dict[str, str] | None = None) -> dict[str, Any]:
        """Save a portable definition. For a new task, optionally bind local positions and device generations in one write.
        Omit definition.name when creating to assign a unique title. Reuse the same request_id after a lost response.
        Supply ID and reviewed revision alone to edit.

        V2 local/remote commands can capture_version=true or verify_version_from an upstream
        capture step ID. Use only a single command printing one public version ID. V2 test
        steps use a device role, test name, fixed parameters and when=success. Never replay
        terminal commands in place of a managed test.
        """
        params = {"definition": definition, "request_id": request_id}
        if id is not None:
            params["id"] = id
        if revision is not None:
            params["revision"] = revision
        if bindings is not None:
            params["bindings"] = bindings
        if expected_target_generations is not None:
            params["expected_target_generations"] = expected_target_generations
        return await rpc("workflow.save", params)

    @tool("bind")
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

    @tool("export")
    async def workflow_export(id: str, revision: int, scripts: list[str] | None = None,
                              workspace_role: str | None = None) -> dict[str, Any]:
        """Export a definition, optionally including explicitly selected relative script files."""
        return await rpc("workflow.export", {"id": id, "revision": revision, "scripts": scripts or [],
                                             "workspace_role": workspace_role})

    @tool("import-preview")
    async def workflow_import_preview(content_b64: str) -> dict[str, Any]:
        """Inspect a base64 JSON or ZIP workflow file, its scripts and SHA-256 without executing it."""
        return await rpc("workflow.import-preview", {"content_b64": content_b64})

    @tool("import")
    async def workflow_import(content_b64: str, sha256: str, request_id: str) -> dict[str, Any]:
        """Import the reviewed bytes as an independent unbound copy; the request ID prevents duplicate imports."""
        return await rpc("workflow.import", {"content_b64": content_b64, "sha256": sha256, "request_id": request_id})

    @tool("run-config")
    async def workflow_run_config(id: str, revision: int, run_settings: dict[str, Any] | None = None,
                                  environment_id: str | None = None) -> dict[str, Any]:
        """Find the effective roles, editable path fields and missing values for a proposed run.

        run_settings may include bindings {role: alias_or_directory} and paths {step_id: {field: path}}.
        Alternatively pass environment_id alone to inspect a saved environment.
        """
        params: dict[str, Any] = {"id": id, "revision": revision}
        if run_settings is not None:
            params["run_settings"] = run_settings
        if environment_id is not None:
            params["environment_id"] = environment_id
        return await rpc("workflow.run-config", params)

    @tool("preflight")
    async def workflow_preflight(id: str, revision: int, run_settings: dict[str, Any] | None = None,
                                 environment_id: str | None = None) -> dict[str, Any]:
        """Check locations, files, version checks and managed test previews.

        Use environment_id or run_settings, never both. Review the plan and retain the review_token.
        """
        params: dict[str, Any] = {"id": id, "revision": revision}
        if run_settings is not None:
            params["run_settings"] = run_settings
        if environment_id is not None:
            params["environment_id"] = environment_id
        return await rpc("workflow.preflight", params)

    @tool("run")
    async def workflow_run(id: str, revision: int, request_id: str,
                           run_settings: dict[str, Any] | None = None, review_token: str | None = None,
                           wait: float = 0, environment_id: str | None = None,
                           repeat_from: str | None = None) -> dict[str, Any]:
        """Start a run, using the same environment_id or run_settings and token from preflight.

        For an unchanged read-only check, use repeat_from=repeat_of alone instead of a new review.
        Save the request ID before submitting and query it after a lost reply. Set wait in seconds for a report.
        """
        params: dict[str, Any] = {"id": id, "revision": revision, "request_id": request_id}
        if run_settings is not None:
            params["run_settings"] = run_settings
        if environment_id is not None:
            params["environment_id"] = environment_id
        if review_token is not None:
            params["review_token"] = review_token
        if repeat_from is not None:
            params["repeat_from"] = repeat_from
        return await guarded(agent_actions.workflow_run(client.call, params, wait))

    @tool("request-get")
    async def workflow_request_get(id: str, request_id: str) -> dict[str, Any]:
        """Find the original run by workflow and request ID, without dispatching more steps."""
        return await rpc("workflow.request-get", {"id": id, "request_id": request_id})

    @tool("runs")
    async def workflow_runs(id: str | None = None, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        """List runs started by any caller; filter by workflow ID if desired."""
        params = {"limit": limit, "offset": offset}
        if id is not None:
            params["id"] = id
        return await rpc("workflow.runs", params)

    @tool("status")
    async def workflow_status(run_id: str) -> dict[str, Any]:
        """Read a run's original step records, evidence and resource IDs."""
        return await rpc("workflow.status", {"run_id": run_id})

    @tool("approve")
    async def workflow_approve(run_id: str, step_id: str, test_run_id: str | None = None) -> dict[str, Any]:
        """Approve a manual step, or apply a verified original test verdict and continue undispatched steps.

        Only supply test_run_id from a step with can_apply_test_result and authorization to continue.
        """
        params = {"run_id": run_id, "step_id": step_id}
        if test_run_id is not None:
            params["test_run_id"] = test_run_id
        return await rpc("workflow.approve", params)

    @tool("select-file")
    async def workflow_select_file(run_id: str, step_id: str, path: str, expected_request_id: str) -> dict[str, Any]:
        """Select a reviewed file from the waiting step's candidates. Use its original resource.request_id."""
        return await rpc("workflow.select-file", {"run_id": run_id, "step_id": step_id, "path": path,
                                                 "expected_request_id": expected_request_id})

    @tool("resolve-conflict")
    async def workflow_resolve_conflict(run_id: str, step_id: str, expected_request_id: str,
                                        conflict_id: str, decision: Literal["keep", "overwrite"]) -> dict[str, Any]:
        """Apply the user's choice for this exact file. Keep stops the run. Overwrite replaces it once and continues.
        Use the waiting step's resource.request_id and conflict.id. Read workflow_status after a lost reply."""
        return await rpc("workflow.resolve-conflict", {"run_id": run_id, "step_id": step_id,
                         "expected_request_id": expected_request_id, "conflict_id": conflict_id, "decision": decision})

    @tool("retry")
    async def workflow_retry(run_id: str, step_id: str, expected_request_id: str) -> dict[str, Any]:
        """After explicit authorization, rerun the reviewed failed step and its unstarted suffix in the original run.
        Read retryable_step from workflow_status. Earlier lines of the failed step might already have had effects."""
        return await rpc("workflow.retry", {"run_id": run_id, "step_id": step_id,
                                           "expected_request_id": expected_request_id})

    @tool("stop")
    async def workflow_stop(run_id: str) -> dict[str, Any]:
        """Stop future dispatch; consult evidence for the status of previously dispatched work."""
        return await rpc("workflow.stop", {"run_id": run_id})

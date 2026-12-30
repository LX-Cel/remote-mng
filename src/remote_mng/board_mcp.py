"""Agent tools for the exact same board selection, evidence and recovery as the CLI."""
from __future__ import annotations

from typing import Any

from . import board_actions as board


def register(server, client, rpc, guarded, read_only, mutate, compact):
    @server.tool(annotations=read_only)
    async def project_context(project: str | None = None, suite: str | None = None) -> dict[str, Any]:
        """Find project suites and board bindings. Match role_actions to target_list(with_identity=true) before binding."""
        return await rpc("project.context", {"project": board.project_root(project), "suite": suite})

    @server.tool(annotations=mutate)
    async def verify_run(project: str | None = None, suite: str | None = None, target: str | None = None,
                         artifact: str | None = None, request_id: str | None = None, wait: float = 60,
                         workflow: str | None = None, environment: str | None = None,
                         review_token: str | None = None) -> dict[str, Any]:
        """Run an authorized, locally reviewed board suite. Only verdict=pass proves TI passed. Never replay."""
        options = board.selection(project, suite, target, artifact, workflow, environment)
        return await guarded(board.execute(client.call, options, request_id, wait, review_token))

    @server.tool(annotations=read_only)
    async def verify_resume(run_id: str | None = None, request_id: str | None = None, wait: float = 60) -> dict[str, Any]:
        """Follow the original run or submission ID, without ever resubmitting input."""
        return await guarded(board.observe(client.call, run_id, request_id=request_id, wait=wait))

    @server.tool(annotations=read_only)
    async def verify_preflight(project: str | None = None, suite: str | None = None, target: str | None = None,
                               artifact: str | None = None, workflow: str | None = None,
                               environment: str | None = None, deploy: bool = False) -> dict[str, Any]:
        """Review devices, scripts, steps, package and TI without dispatch. Workflow uses the local UI default."""
        options = board.selection(project, suite, target, artifact, workflow, environment, "deploy" if deploy else "verify")
        return await rpc("verify.preflight", {"selection": options})

    if compact:
        return

    @server.tool(annotations=mutate)
    async def project_init(suite: str, project: str | None = None, workflow: str | None = None,
                           definition: dict[str, Any] | None = None) -> dict[str, Any]:
        """Create a new .remote-mng suite from a reviewed definition or existing workflow, without local bindings."""
        return await guarded(board.save_recipe(client.call, project, suite, workflow=workflow, definition=definition))

    @server.tool(annotations=mutate)
    async def project_bind(suite: str, target: str, project: str | None = None, settings: dict[str, Any] | None = None,
                           review_token: str | None = None, default: bool = False) -> dict[str, Any]:
        """Preview role bindings/paths. Supply the exact token only after reviewing the proposed local board binding."""
        return await rpc("project.bind", {"project": board.project_root(project), "suite": suite, "target": target,
                         "settings": settings, "review_token": review_token, "default": default})

    @server.tool(annotations=mutate)
    async def deploy(project: str | None = None, suite: str | None = None, target: str | None = None,
                     artifact: str | None = None, request_id: str | None = None, wait: float = 60,
                     workflow: str | None = None, environment: str | None = None,
                     review_token: str | None = None) -> dict[str, Any]:
        """Run a deployment-only suite, verifying the running version. Never interprets deployment as passing TI."""
        options = board.selection(project, suite, target, artifact, workflow, environment, "deploy")
        return await guarded(board.execute(client.call, options, request_id, wait, review_token))

    @server.tool(annotations=read_only)
    async def verify_batch_preview(targets: list[str], project: str | None = None, suite: str | None = None,
                                   artifact: str | None = None) -> dict[str, Any]:
        """Review an ordered batch without starting it. Pass review_token to verify_batch."""
        return await guarded(board.batch(client.call, project, suite, targets, artifact=artifact, preview=True))

    @server.tool(annotations=mutate)
    async def verify_batch(targets: list[str], project: str | None = None, suite: str | None = None,
                           artifact: str | None = None, request_id: str | None = None, wait: float = 60,
                           review_token: str | None = None) -> dict[str, Any]:
        """Preflight every named board, then compare individual run IDs, package hashes, versions and verdicts."""
        return await guarded(board.batch(client.call, project, suite, targets, artifact=artifact,
                                         request_id=request_id, wait=wait, review_token=review_token))

    @server.tool(annotations=read_only)
    async def verify_report(run_id: str, baseline: str | None = None) -> dict[str, Any]:
        """Read the timeline and compare evidence to a prior successful or selected run of this suite."""
        return await guarded(board.observe(client.call, run_id, baseline=baseline, full=True))

    @server.tool(annotations=read_only)
    async def verify_diagnose(run_id: str) -> dict[str, Any]:
        """Find discrepancy, missing receipts, failed step and log references without reconnecting."""
        return await guarded(board.observe(client.call, run_id, full=True))

    @server.tool(annotations=mutate)
    async def verify_learn(run_id: str, suite: str, project: str | None = None) -> dict[str, Any]:
        """Extract a proven successful verification into a new local project file for review. No execution."""
        return await guarded(board.save_recipe(client.call, project, suite, run_id=run_id))

    @server.tool(annotations=mutate)
    async def verify_export(run_id: str, output: str) -> dict[str, Any]:
        """Export structured verification evidence to a new local file, excluding raw logs."""
        return await guarded(board.export(client.call, run_id, output))

    @server.tool(annotations=mutate)
    async def verify_release(run_id: str, confirmed_request_id: str) -> dict[str, Any]:
        """Release only after explicit human confirmation that remote work ended. Unknown stays unknown."""
        return await rpc("verify.release", {"run_id": run_id, "confirmed_request_id": confirmed_request_id})

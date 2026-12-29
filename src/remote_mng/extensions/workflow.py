"""Optional workflow steps retain the reviewed package identity and original request ID."""
import asyncio

from ..errors import RemoteError
from .contract import arguments, encode, require, workflow_requirements
from .host import resolve
from .packages import sha


def _plan(spec, permissions, context):
    rules = workflow_requirements(permissions)
    role = spec.get("role", "")
    source = spec.get("evidence_from")
    require(rules["available"], "The requested evidence is unavailable in a workflow step")
    plan = {}
    if rules["sources"]:
        # The workflow validator has already checked the full ancestor graph,
        # including intermediate report or confirmation steps.
        require(source and context, "Choose a preceding step supplying evidence")
        prior = next((s for s in context["definition"]["steps"] if s["id"] == source), None)
        require(prior and prior["kind"] in rules["sources"], "Choose a compatible evidence source")
        devices = context["devices"]
        origin, destination = prior.get("from_role"), prior["role"]
        operation = "operation_id"
        if prior["kind"] == "transfer" and origin:
            # The destination receipt describes delivery. A remote source can also
            # be selected explicitly to inspect the download part of a relay.
            role = role or (destination if destination in devices else origin)
            require(role in devices and role in (origin, destination), "Select a transfer endpoint")
            operation = "upload_operation_id" if role == destination else "download_operation_id"
        elif destination in devices:
            require(not role or role == destination, "The evidence belongs to another device")
            role = destination
        if "file.metadata.read" in permissions or "evidence.read" in permissions:
            plan["operation_id"] = operation
        if "session.output.read" in permissions:
            plan["session_id"] = "session_id"
    else:
        require(not source, "This action does not accept an evidence source")
    if "target.read" in permissions:
        require(role, "Choose a device role for this step")
    return {"role": role, "resources": plan}


def preview(manager, spec, context=None):
    package, action, settings = resolve(manager.extensions.registry, spec["capability"],
                                        contribution="workflow.steps", metadata_only=True)
    values = arguments(spec.get("input", {}), action["input"])
    arguments(settings, package.spec.get("settings", {"type": "object"}))
    return {"action": spec["capability"], "version": package.spec["version"], "sha256": package.digest,
            "permissions": action["permissions"], "settings_sha256": sha(encode(settings)),
            "input": values, **_plan(spec, action["permissions"], context)}


async def execute(executor, spec, record):
    context = executor.context
    approved = context["extensions"][spec["id"]]
    role = approved["role"]
    scope = {"target": executor._target(role), **context["devices"][role]} if role else {}
    if source := spec.get("evidence_from"):
        previous = next(step for step in executor.run["steps"] if step["id"] == source)
        resource = previous.get("resource", {})
        for field, key in approved["resources"].items():
            value = resource.get(key)
            if key == "download_operation_id" and not value:
                value = resource.get("snapshot_download_operation_id")
            require(value, "The selected step has no available evidence")
            scope[field] = value
    request = "step-" + record["resource"]["request_id"]
    host = executor.manager.extensions
    evidence = {"extension_request_id": request, "extension_sha256": approved["sha256"],
                "capability": spec["capability"]}
    executor._mark(record, **evidence)
    try:
        receipt = await host.start(spec["capability"], request, spec.get("input"), scope, approved["sha256"],
                                   contribution="workflow.steps", settings_hash=approved["settings_sha256"])
        while receipt["state"] == "running":
            receipt = await host.get(request, wait=2)
    except asyncio.CancelledError:
        if request in host.active:
            await host.cancel(request)
        raise
    except RemoteError as exc:
        return {"state": "failed", "evidence": evidence, "error": exc.as_dict()}
    if receipt["state"] != "succeeded":
        state = "unknown" if receipt["state"] == "unknown" else "failed"
        return {"state": state, "evidence": evidence, "error": receipt.get("error", {"code": "cancelled"})}
    # Keep the full bounded structured output in the journal. Workflow evidence cannot
    # override the version, artifact or TI proof owned by the core.
    output = encode(receipt["output"])
    evidence["output_sha256"] = sha(output)
    evidence["output_truncated"] = len(output) > 4096
    return {"state": "succeeded", "output": "" if evidence["output_truncated"] else output.decode(),
            "evidence": evidence}

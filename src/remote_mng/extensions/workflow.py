"""Optional workflow steps retain the reviewed package identity and original request ID."""
import asyncio

from ..errors import RemoteError
from .contract import arguments, encode, require
from .host import resolve
from .packages import sha


def preview(manager, spec):
    package, action, settings = resolve(manager.extensions.registry, spec["capability"],
                                        contribution="workflow.steps", metadata_only=True)
    arguments(spec.get("input", {}), action["input"])
    arguments(settings, package.spec.get("settings", {"type": "object"}))
    if "session.output.read" in action["permissions"]:
        require(spec.get("evidence_from"), "Choose a previous terminal step to supply output")
    if "target.read" in action["permissions"]:
        require(spec.get("role"), "Choose a device role for this step")
    return {"action": spec["capability"], "version": package.spec["version"], "sha256": package.digest,
            "permissions": action["permissions"], "settings_sha256": sha(encode(settings))}


async def execute(executor, spec, record):
    context = executor.context
    role = spec["role"]
    scope = {"target": executor._target(role), **context["devices"][role]} if role else {}
    if source := spec.get("evidence_from"):
        previous = next(step for step in executor.run["steps"] if step["id"] == source)
        resource = previous.get("resource", {})
        for field in ("session_id", "operation_id"):
            if resource.get(field):
                scope[field] = resource[field]
        if not ({"session_id", "operation_id"} & scope.keys()):
            raise RemoteError("invalid_extension", "The selected step has no available evidence")
    approved = context["extensions"][spec["id"]]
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
    return {"state": "succeeded", "output": output.decode() if len(output) <= 4096 else request,
            "evidence": evidence}

"""Preserve reviewed device identity in CLI and MCP operations."""


def target_params(target, generation, fingerprint):
    params = {"target": target}
    if generation is not None or fingerprint is not None:
        params.update(expected_target_generation=generation, expected_target_config_fingerprint=fingerprint)
    return params


def helper_params(target, revision, generation):
    params = {"target": target}
    if revision is not None:
        params["expected_revision"] = revision
    if generation is not None:
        params["expected_target_generation"] = generation
    return params


async def configure_monitor(rpc, target, settings, revision, generation, fingerprint):
    """Bind omitted guards to one local snapshot, preserving explicitly reviewed values."""
    if None in (revision, generation, fingerprint):
        current = await rpc("monitor.status", {"target": target})
        if revision is None:
            revision = current["revision"]
        if generation is None:
            generation = current["target_generation"]
        if fingerprint is None:
            fingerprint = current["target_config_fingerprint"]
    return await rpc("monitor.configure", {
        "target": target, "settings": settings, "expected_revision": revision,
        "expected_generation": generation, "expected_config_fingerprint": fingerprint,
    })

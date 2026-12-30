"""Typed administration tools for the full MCP server. Never accept credential values."""
from typing import Any, Literal


def register(server, rpc, source, read_only, mutate):
    async def call(action, **params):
        return await rpc("console.call", {"action": action, "params": params})

    @server.tool(annotations=read_only)
    async def settings_get() -> dict[str, Any]:
        """Read effective local defaults and the current shared configuration revision, without connecting."""
        return await call("settings.get")

    @server.tool(annotations=mutate)
    async def settings_patch(patch: dict[str, Any], expected_revision: str, dry_run: bool = True) -> dict[str, Any]:
        """Preview or apply a merge patch for default_timeout and local_log_max_bytes."""
        return await call("settings.patch", patch=patch, expected_revision=expected_revision, dry_run=dry_run)

    @server.tool(annotations=read_only)
    async def config_export() -> dict[str, Any]:
        """Export all local definitions with credential references only. Keep configuration private."""
        return await call("config.export")

    @server.tool(annotations=read_only)
    async def config_backups() -> dict[str, Any]:
        """List local configuration backups available for review and restoration."""
        return await call("config.backups")

    @server.tool(annotations=mutate)
    async def config_import(config: dict[str, Any], expected_revision: str, dry_run: bool = True) -> dict[str, Any]:
        """Preview a full replacement from an export. Apply only after reviewing removals and redirects."""
        return await call("config.import", config=config, expected_revision=expected_revision, dry_run=dry_run)

    @server.tool(annotations=mutate)
    async def config_restore(backup: str, expected_revision: str, dry_run: bool = True) -> dict[str, Any]:
        """Preview or apply a full replacement from one exact filename returned by config_backups."""
        return await call("config.restore", backup=backup, expected_revision=expected_revision, dry_run=dry_run)

    @server.tool(annotations=read_only)
    async def target_get(name: str) -> dict[str, Any]:
        """Read identity, credential readiness, password_endpoints and file_key_endpoints for the actual SSH key sources."""
        return await call("target.get", name=name)

    @server.tool(annotations=mutate)
    async def target_enroll(connection: str) -> dict[str, Any]:
        """Add or find one SSH alias, user@host, static SSH command or telnet HOST [PORT]. Never send secrets."""
        return await call("target.enroll", connection=connection)

    @server.tool(annotations=mutate)
    async def target_rename(name: str, display_name: str, expected_target_generation: str,
                            expected_display_name: str | None = None) -> dict[str, Any]:
        """Rename locally. Keep using name for commands. Use the displayed name as a guard when undoing."""
        expected = {"expected_display_name": expected_display_name} if expected_display_name is not None else {}
        return await call("target.rename", name=name, display_name=display_name,
                          expected_target_generation=expected_target_generation, **expected)

    @server.tool(annotations=read_only)
    async def target_ssh_preview(connection: str | None = None) -> dict[str, Any]:
        """Preview an SSH alias or a basic ssh command locally. Never supply passwords or private key contents."""
        return await call("target.ssh-preview", connection=connection)

    @server.tool(annotations=mutate)
    async def target_save(name: str, config: dict[str, Any], expected_revision: str,
                          mode: Literal["create", "replace"] = "create", remember_password: bool = False,
                          dry_run: bool = True, expected_target_generation: str | None = None,
                          expected_target_config_fingerprint: str | None = None,
                          expected_credential_revision: str | None = None) -> dict[str, Any]:
        """Use references only. Apply replacements with both device identifiers from preview.
        To persist existing passwords, obtain approval and pass the reviewed credential_revision.
        """
        return await call("target.save", name=name, config=config, expected_revision=expected_revision,
                          mode=mode, remember_password=remember_password, dry_run=dry_run,
                          expected_credential_revision=expected_credential_revision,
                          expected_target_generation=expected_target_generation,
                          expected_target_config_fingerprint=expected_target_config_fingerprint)

    @server.tool(annotations=read_only)
    async def hostkey_probe(name: str, route: Literal["target", "jump", "transfer", "transfer.jump"] = "target",
                            expected_target_generation: str | None = None,
                            expected_target_config_fingerprint: str | None = None) -> dict[str, Any]:
        """Probe one untrusted SSH key. Obtain independent verification before trusting any fingerprint."""
        return await call("hostkey.probe", name=name, route=route, expected_target_generation=expected_target_generation,
                          expected_target_config_fingerprint=expected_target_config_fingerprint)

    @server.tool(annotations=mutate)
    async def hostkey_trust(probe_id: str, fingerprint: str, expected_revision: str, confirmed: bool = False,
                            replace: bool = False, dry_run: bool = True) -> dict[str, Any]:
        """Confirm one independently verified fingerprint. Never auto-trust a probe or silently replace a key."""
        return await call("hostkey.trust", probe_id=probe_id, fingerprint=fingerprint, confirmed=confirmed,
                          expected_revision=expected_revision, replace=replace, dry_run=dry_run)

    @server.tool(annotations=read_only)
    async def credential_list() -> dict[str, Any]:
        """Read local reference usage and vault state. Secret input belongs in the local CLI hidden prompt."""
        return await call("credential.list")

    @server.tool(annotations=mutate)
    async def credential_delete(reference: str, expected_revision: str, confirmed: bool = False) -> dict[str, Any]:
        """After explicit user confirmation, delete one exact reference using the revision from credential_list."""
        return await call("credential.delete", name=reference, expected_revision=expected_revision, confirmed=confirmed)

    @server.tool(annotations=read_only)
    async def target_password_status(name: str, request_id: str) -> dict[str, Any]:
        """Recover an existing CLI password update by its original ID without reading or sending any password."""
        return await rpc("target.password.status", {"name": name, "request_id": request_id})

    @server.tool(annotations=mutate)
    async def target_password_remember(name: str, expected_revision: str, dry_run: bool = True,
                                       expected_target_generation: str | None = None,
                                       expected_target_config_fingerprint: str | None = None,
                                       request_id: str | None = None,
                                       expected_credential_revision: str | None = None) -> dict[str, Any]:
        """Preview first. With approval apply with credential_revision, both device identities and a stable request_id."""
        receipt = {"request_id": request_id} if request_id is not None else {}
        return await call("target.password.save", name=name, remember_password=True,
                          expected_revision=expected_revision, dry_run=dry_run, **receipt,
                          expected_credential_revision=expected_credential_revision,
                          expected_target_generation=expected_target_generation,
                          expected_target_config_fingerprint=expected_target_config_fingerprint)

    @server.tool(annotations=mutate)
    async def vault_lock() -> dict[str, Any]:
        """Lock the local vault. Existing saved passwords are retained."""
        return await call("vault.lock")

    @server.tool(annotations=mutate)
    async def vault_unlock() -> dict[str, Any]:
        """Unlock using system protection. For passphrase vaults use rmg vault unlock in a local terminal."""
        return await rpc("vault.unlock", {})

    @server.tool(annotations=mutate)
    async def vault_setup() -> dict[str, Any]:
        """Enable saved credentials via system protection. Passphrase setup requires the hidden local CLI prompt."""
        return await rpc("vault.setup", {})

    @server.tool(annotations=read_only)
    async def device_group_list() -> dict[str, Any]:
        """Read group IDs, membership and the local group revision."""
        return await call("device_group.list")

    @server.tool(annotations=mutate)
    async def device_group_create(name: str, expected_revision: int,
                                  targets: list[dict[str, str]] | None = None) -> dict[str, Any]:
        """Create a device group. Optional targets each require name and generation from target_get."""
        return await call("device_group.create", name=name, expected_revision=expected_revision, targets=targets or [])

    @server.tool(annotations=mutate)
    async def device_group_rename(group_id: str, name: str, expected_revision: int) -> dict[str, Any]:
        """Rename one device group at the reviewed group revision."""
        return await call("device_group.rename", group_id=group_id, name=name, expected_revision=expected_revision)

    @server.tool(annotations=mutate)
    async def device_group_move(group_id: str | None, targets: list[dict[str, str]],
                                expected_revision: int) -> dict[str, Any]:
        """Move devices ({name, generation} each) to a group. Explicit null removes group membership."""
        return await call("device_group.move", group_id=group_id, targets=targets, expected_revision=expected_revision)

    @server.tool(annotations=mutate)
    async def device_group_dissolve(group_id: str, expected_revision: int) -> dict[str, Any]:
        """Dissolve one group, retaining devices as ungrouped."""
        return await call("device_group.dissolve", group_id=group_id, expected_revision=expected_revision)

    @server.tool(annotations=read_only)
    async def profile_list() -> dict[str, Any]:
        """Read named interactive terminal profiles without connecting."""
        return {"profiles": await rpc("profile.list", {})}

    @server.tool(annotations=read_only)
    async def profile_get(name: str) -> dict[str, Any]:
        """Read one interactive profile and the revision for editing or testing."""
        return await call("profile.get", name=name)

    @server.tool(annotations=mutate)
    async def profile_create(name: str, config: dict[str, Any], expected_revision: str,
                             dry_run: bool = True) -> dict[str, Any]:
        """Validate or save a new profile: enter, prompt regex, exit, exit_prompt regex, timeout. Use settings_get revision."""
        return await call("profile.create", name=name, config=config, expected_revision=expected_revision, dry_run=dry_run)

    @server.tool(annotations=mutate)
    async def profile_patch(name: str, patch: dict[str, Any], expected_revision: str,
                            dry_run: bool = True) -> dict[str, Any]:
        """Preview or apply an interactive profile merge patch. Null clears a field."""
        return await call("profile.patch", name=name, patch=patch, expected_revision=expected_revision, dry_run=dry_run)

    @server.tool(annotations=mutate)
    async def profile_delete(name: str, expected_revision: str, dry_run: bool = True) -> dict[str, Any]:
        """Preview or delete one interactive profile after authorization."""
        return await call("profile.delete", name=name, expected_revision=expected_revision, dry_run=dry_run)

    @server.tool(annotations=mutate)
    async def profile_test(name: str, target: str, request_id: str, expected_revision: str,
                           expected_target_generation: str | None = None,
                           expected_target_config_fingerprint: str | None = None) -> dict[str, Any]:
        """Enter a named profile in a new session. Check profile_observation.matched, retain control and close when done."""
        return await rpc("session.open", {
            "target": target, "source": source, "profile": name, "request_id": request_id,
            "expected_revision": expected_revision, "expected_target_generation": expected_target_generation,
            "expected_target_config_fingerprint": expected_target_config_fingerprint,
        })

    @server.tool(annotations=read_only)
    async def template_list() -> dict[str, Any]:
        """List named operations and their configuration revision without running anything."""
        return await call("template.list")

    @server.tool(annotations=read_only)
    async def template_get(name: str) -> dict[str, Any]:
        """Read a named operation and its revision before editing or running it."""
        return await call("template.get", name=name)

    @server.tool(annotations=mutate)
    async def template_create(name: str, config: dict[str, Any], expected_revision: str,
                              dry_run: bool = True) -> dict[str, Any]:
        """Validate or create a named exec or job operation with a command. No execution."""
        return await call("template.create", name=name, config=config, expected_revision=expected_revision, dry_run=dry_run)

    @server.tool(annotations=mutate)
    async def template_patch(name: str, patch: dict[str, Any], expected_revision: str,
                             dry_run: bool = True) -> dict[str, Any]:
        """Preview or apply a command template merge patch. Null clears a field."""
        return await call("template.patch", name=name, patch=patch, expected_revision=expected_revision, dry_run=dry_run)

    @server.tool(annotations=mutate)
    async def template_delete(name: str, expected_revision: str, dry_run: bool = True) -> dict[str, Any]:
        """Preview or delete one named operation after authorization."""
        return await call("template.delete", name=name, expected_revision=expected_revision, dry_run=dry_run)

    @server.tool(annotations=mutate)
    async def template_run(name: str, target: str, request_id: str, expected_revision: str,
                           dry_run: bool = True) -> dict[str, Any]:
        """Preview or submit a reviewed operation. Retain the task ID. Reuse the request ID on a lost reply."""
        return await call("template.run", name=name, target=target, request_id=request_id,
                          expected_revision=expected_revision, dry_run=dry_run)

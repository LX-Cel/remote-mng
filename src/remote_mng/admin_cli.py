"""Explicit local administration commands backed by the shared transactions."""
from __future__ import annotations

import json
import os
from pathlib import Path

from .errors import RemoteError


def add_connection(parser, *, required):
    group = parser.add_mutually_exclusive_group(required=required)
    group.add_argument("connection", nargs="?", help="Alias, address, SSH command or telnet HOST [PORT]. No secrets")
    group.add_argument("--stdin", action="store_true", help="Read one UTF-8 connection line from a pipe")


def read_connection(args, read_secret):
    if args.stdin or args.connection == "-":
        # Windows text pipelines can prefix a single UTF-8 BOM. Never trim a real credential.
        return read_secret("", stdin=True, minimum=1, maximum=4097).removeprefix("\ufeff")
    return args.connection


def add_commands(sub, groups, targets, profiles, templates, vault, passwords):
    def command(parent, name, help_text):
        parser = sub(parent, name, help_text, allow_abbrev=False, track_task=False)
        parser.set_defaults(admin_command=True)
        return parser

    def reviewed(parser, *, file=False):
        if file:
            parser.add_argument("--file", required=True, help="JSON object, or '-' for stdin. Use references for secrets")
        parser.add_argument("--revision", help="Required for --apply. Use the revision returned by preview")
        parser.add_argument("--apply", action="store_true", help="Apply this reviewed change. Default is preview only")

    for parent, kind in ((profiles, "profile"), (templates, "template")):
        for verb, label in (("create", "Create a new"), ("patch", "Merge a JSON patch into a"), ("delete", "Delete a")):
            parser = command(parent, verb, f"{label} named {kind} without running it")
            parser.add_argument("name")
            reviewed(parser, file=verb != "delete")
    test = command(profiles, "test", "Open the reviewed profile in a new controlled terminal. Inspect entry evidence and close it when finished")
    test.add_argument("name")
    test.add_argument("--target", required=True)
    test.add_argument("--request-id", required=True, help="Stable session opening ID. Reuse after a lost receipt")
    test.add_argument("--revision", required=True, help="Exact revision from profile get")
    add_binding(test)

    settings = sub(groups, "settings", "Review and update local defaults").add_subparsers(dest="action", required=True)
    command(settings, "get", "Read effective timeout and log limits and the shared configuration revision")
    reviewed(command(settings, "patch", "Change default_timeout or local_log_max_bytes"), file=True)
    config = sub(groups, "config", "Back up or restore local configuration").add_subparsers(dest="action", required=True)
    export = command(config, "export", "Export configuration with credential references, excluding vault contents")
    export.add_argument("--output", help="Write to a new local JSON file instead of printing the configuration")
    command(config, "backups", "List local configuration backups")
    reviewed(command(config, "import", "Replace local configuration from a reviewed export"), file=True)
    restore = command(config, "restore", "Restore a reviewed backup, replacing the current local configuration")
    restore.add_argument("backup", help="Exact filename from config backups")
    reviewed(restore)

    command(vault, "lock", "Lock the local vault without deleting any saved passwords")
    remember = command(passwords, "remember", "Persist only the existing temporary login password without retyping it")
    remember.add_argument("name", metavar="DEVICE")
    reviewed(remember)
    add_binding(remember)
    remember.add_argument("--request-id", help="Keep a recoverable receipt with --apply and both reviewed device identifiers")
    credentials = sub(groups, "credential", "Manage local credential references without printing values",
                      allow_abbrev=False, track_task=False).add_subparsers(dest="action", required=True)
    command(credentials, "list", "Check local credential references, availability, usage and configuration revision")
    setter = command(credentials, "set", "Set a temporary named credential through a hidden local prompt")
    setter.add_argument("name")
    setter.add_argument("--stdin", action="store_true", help="Read one secret from a trusted local provider")
    delete = command(credentials, "delete", "Delete the exact local reference. Linked logins may stop working")
    delete.add_argument("reference", help="Exact memory: or vault: reference from credential list")
    delete.add_argument("--revision", required=True, help="Revision from credential list")
    delete.add_argument("--confirm", required=True, action="store_true", help="Confirm irreversible credential deletion")

    command(targets, "get", "Read device configuration, identity and login readiness locally").add_argument("name")
    enroll = command(targets, "enroll", "Add or find one SSH/Telnet connection locally without logging in")
    add_connection(enroll, required=True)
    rename = command(targets, "rename", "Change the local display name without changing the device ID or connection")
    rename.add_argument("name", metavar="DEVICE")
    rename.add_argument("display_name")
    rename.add_argument("--expected-generation", required=True, help="target_generation from target get")
    rename.add_argument("--expected-name", help="Only replace this display name")
    save = command(targets, "save", "Save a complete device definition with credential references")
    save.add_argument("name")
    save.add_argument("--replace", action="store_true", help="Replace a definition. Apply with --expected-generation and --expected-fingerprint from preview")
    save.add_argument("--remember-password", action="store_true", help="Persist available temporary login, jump and transfer passwords")
    reviewed(save, file=True)
    add_binding(save)
    for parser in (remember, save):
        parser.add_argument("--credential-revision", help="credential_revision from preview when persisting temporary passwords")
    keys = sub(targets, "hostkey", "Independently verify one SSH endpoint at a time",
               allow_abbrev=False, track_task=False).add_subparsers(dest="key_action", required=True)
    probe = command(keys, "probe", "Read an untrusted SSH fingerprint without accepting it")
    probe.add_argument("name")
    probe.add_argument("--route", choices=("target", "jump", "transfer", "transfer.jump"), default="target")
    add_binding(probe)
    trust = command(keys, "trust", "Trust exactly one independently verified endpoint and key")
    trust.add_argument("probe_id")
    trust.add_argument("--fingerprint", required=True, help="Exact SHA256 fingerprint from an independent trusted source")
    trust.add_argument("--revision", required=True, help="Revision from the same probe")
    trust.add_argument("--confirm", action="store_true", required=True, help="Confirm independent verification")
    trust.add_argument("--replace", action="store_true", help="Explicitly authorize replacing a different previous key")
    trust.add_argument("--apply", action="store_true", help="Save this reviewed key. Default is preview only")


def add_binding(parser):
    parser.add_argument("--expected-generation", help="Reviewed target_generation from target get")
    parser.add_argument("--expected-fingerprint", help="Reviewed target_config_fingerprint from target get")


def _write_export(output, result):
    path = Path(output).expanduser()
    try:
        with open(path, "x", encoding="utf-8", opener=lambda name, flags: os.open(name, flags, 0o600)) as file:
            json.dump(result, file, ensure_ascii=False)
    except FileExistsError as exc:
        raise RemoteError("output_exists", "Choose a new output file. The existing file was preserved") from exc
    return {"path": str(path), "includes_credentials": False}


async def dispatch(client, args, read_json, read_secret):
    if args.task or args.step_id or args.label:
        raise RemoteError("invalid_arguments", "Administration commands cannot be recorded as remote task steps")

    async def call(action, **params):
        return await client.call("console.call", {"action": action, "params": params})

    action = f"{args.group}.{args.action}"
    if action == "target.enroll":
        return await call(action, connection=read_connection(args, read_secret))
    if action == "target.rename":
        expected = {"expected_display_name": args.expected_name} if args.expected_name is not None else {}
        return await call(action, name=args.name, display_name=args.display_name,
                          expected_target_generation=args.expected_generation, **expected)
    params = {}
    if hasattr(args, "expected_generation"):
        if args.expected_generation is not None or args.expected_fingerprint is not None:
            params.update(expected_target_generation=args.expected_generation,
                          expected_target_config_fingerprint=args.expected_fingerprint)
    if action == "profile.test":
        return await client.call("session.open", {
            **params, "target": args.target, "profile": args.name, "request_id": args.request_id,
            "expected_revision": args.revision, "source": client.caller,
        })
    if action == "target.hostkey":
        if args.key_action == "probe":
            return await call("hostkey.probe", name=args.name, route=args.route, **params)
        return await call("hostkey.trust", probe_id=args.probe_id, fingerprint=args.fingerprint,
                          expected_revision=args.revision, confirmed=args.confirm, replace=args.replace,
                          dry_run=not args.apply)
    if action == "credential.set":
        value = read_secret("Temporary credential: ", stdin=args.stdin, minimum=1, maximum=65536)
        return await call(action, name=args.name, value=value)
    if action == "credential.delete":
        return await call(action, name=args.reference, expected_revision=args.revision, confirmed=args.confirm)
    if action == "config.export":
        result = await call(action)
        return _write_export(args.output, result) if args.output else result
    if hasattr(args, "name"):
        params["name"] = args.name
    if hasattr(args, "apply"):
        if args.apply and not args.revision:
            raise RemoteError("invalid_arguments", "Preview without --apply, then supply the reviewed --revision")
        if hasattr(args, "file"):
            params["patch" if args.action == "patch" else "config"] = read_json(args.file)
        if getattr(args, "credential_revision", None) is not None:
            params["expected_credential_revision"] = args.credential_revision
        if action == "target.save":
            params.update(mode="replace" if args.replace else "create", remember_password=args.remember_password)
        if action == "target.password" and args.password_action == "remember":
            action = "target.password.save"
            params["remember_password"] = True
            if args.request_id is not None:
                if not args.apply or not args.expected_generation or not args.expected_fingerprint:
                    raise RemoteError("invalid_arguments", "A receipt needs --apply, --expected-generation and --expected-fingerprint from the preview")
                params["request_id"] = args.request_id
        if action == "config.restore":
            params["backup"] = args.backup
        revision = args.revision if args.revision is not None else (await call("settings.get"))["revision"]
        params.update(expected_revision=revision, dry_run=not args.apply)
    return await call(action, **params)

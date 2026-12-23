"""Native transfer workspace commands. Ordinary upload/download stay on transfer.start."""
import math
from pathlib import Path

from .errors import RemoteError


def commands(files, sub, wait_option):
    def add(name, help_text):
        return sub(files, name, help_text, track_task=False, allow_abbrev=False)

    relay = add("relay", "Copy one file between devices by SFTP. Identical files are skipped and conflicts pause")
    relay.add_argument("source_target")
    relay.add_argument("source_remote_path")
    relay.add_argument("target")
    relay.add_argument("remote_path", help="Absolute path with the same filename, or a directory ending in /")
    relay.add_argument("--request-id", help="Stable request ID for recovery after disconnect")
    relay.add_argument("--revision", help="Check config_revision from file list in addition to device identities")
    for peer in ("source", "target"):
        relay.add_argument(f"--{peer}-generation", help=f"Reviewed {peer} target_generation. Supply all four identity fields")
        relay.add_argument(f"--{peer}-fingerprint", help=f"Reviewed {peer} target_config_fingerprint")
    wait_option(relay)

    history = add("history", "Review transfers from all local clients, including the console")
    history.add_argument("--query", default="", help="Filter by device, path, request ID or date")
    history.add_argument("--state")
    history.add_argument("--limit", type=int, default=25)
    history.add_argument("--cursor", help="next_cursor from the previous page")
    add("request-get", "Find a transfer by the original request ID without sending it again").add_argument("request_id")
    for name, description in (
        ("status", "Read progress, outcome and available recovery actions"),
        ("cancel", "Stop a relay. A write in progress can have an unknown outcome"),
        ("resolve", "Resolve a relay conflict. Overwrite requires approval for the observed destination"),
        ("retry", "Resume delivery only when the receipt explicitly permits another attempt"),
    ):
        item = add(name, description)
        item.add_argument("operation_id")
        if name == "resolve":
            item.add_argument("decision", choices=("keep", "overwrite"))
            item.add_argument("--conflict-id", required=True, help="conflict.id from file status")
        if name == "retry":
            item.add_argument("--attempt", type=int, required=True, help="retryable.attempt from file status")
        wait_option(item)

    save = add("save", "Save a completed cached download into a new local file without contacting the device")
    save.add_argument("operation_id")
    save.add_argument("local_path")
    cleanup = add("cleanup", "Preview removal of idle staged files. Cached downloads and retry data may be lost")
    cleanup.add_argument("--expired-only", action="store_true")
    cleanup.add_argument("--apply", action="store_true", help="Remove only the confirmed set of staged files")
    cleanup.add_argument("--expected-plan", help="plan_id from the preview")


async def dispatch(client, args, wait_result):
    if args.task or args.step_id or args.label:
        raise RemoteError("invalid_arguments", "File workspace actions use their own transfer and request IDs")
    if hasattr(args, "wait_timeout") and (not math.isfinite(args.wait_timeout) or args.wait_timeout < 0):
        raise RemoteError("invalid_arguments", "--wait-timeout must be finite and non-negative")
    if args.action == "history":
        return await client.call("file.history", {"query": args.query, "state": args.state,
                                                   "cursor": args.cursor, "limit": args.limit})
    if args.action == "request-get":
        return await client.call("file.request.get", {"request_id": args.request_id})
    if args.action == "cleanup":
        return await client.call("file.cleanup", {"apply": args.apply, "expected_plan": args.expected_plan,
                                                   "expired_only": args.expired_only})
    if args.action == "save":
        return await client.call("file.save", {"operation_id": args.operation_id,
                                                "local_path": str(Path(args.local_path).expanduser().absolute())})
    if args.action == "relay":
        params = {"source_target": args.source_target, "source_remote_path": args.source_remote_path,
                  "target": args.target, "remote_path": args.remote_path}
        if args.request_id is not None:
            params["request_id"] = args.request_id
        if args.revision is not None:
            params["expected_revision"] = args.revision
        for peer in ("source", "target"):
            generation, fingerprint = getattr(args, peer + "_generation"), getattr(args, peer + "_fingerprint")
            if generation is not None or fingerprint is not None:
                params[f"expected_{peer}_generation"] = generation
                params[f"expected_{peer}_config_fingerprint"] = fingerprint
    else:
        params = {"operation_id": args.operation_id}
        if args.action == "resolve":
            params.update(conflict_id=args.conflict_id, action=args.decision)
        if args.action == "retry":
            params.update(attempt=args.attempt)
    result = await client.call("file." + args.action, params)
    if not args.wait:
        return result
    return await wait_result(client, result, method="file.status",
                             params={"operation_id": result["operation_id"]}, timeout=args.wait_timeout)

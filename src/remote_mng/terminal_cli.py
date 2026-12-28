"""The terminal workspace is a view of original receipts, not a second execution path."""
from __future__ import annotations

from .errors import RemoteError


def commands(groups, sub):
    root = sub(groups, "terminal", "Search, compare and reuse local shared terminal evidence", track_task=False)
    actions = root.add_subparsers(dest="action", required=True)

    def action(name, help_text):
        parser = sub(actions, name, help_text, allow_abbrev=False, track_task=False)
        if name != "guide":
            parser.add_argument("session_id", metavar="SESSION", help="Original shared session ID")
        return parser

    blocks = action("blocks", "List commands with their original exit status and output range, newest first")
    blocks.add_argument("--before", help="Next page, use the returned before ID")
    blocks.add_argument("--limit", type=int, default=32, help="Block count (1..64)")
    output = action("output", "Read bounded local output. Use next_offset while has_more, never infer a TI verdict")
    output.add_argument("--block", help="Limit to one command ID with verified boundaries")
    output.add_argument("--query", default="", help="Search text, case insensitive by default")
    output.add_argument("--exclude", default="", help="Suppress matching rows, including context lines")
    output.add_argument("--regex", action="store_true", help="Use bounded regular expressions for both filters")
    output.add_argument("--case-sensitive", action="store_true")
    output.add_argument("--context", type=int, default=0, help="Surrounding rows for each match (0..8)")
    start = output.add_mutually_exclusive_group()
    start.add_argument("--offset", type=int, help="Original byte cursor")
    start.add_argument("--before-offset", type=int, help="Page backward from the returned previous_offset (exclusive)")
    start.add_argument("--tail", action="store_true", help="Latest matching lines in the last page")
    output.add_argument("--limit", type=int, default=160, help="Line limit (1..300)")
    diff = action("compare", "Compare two local command outputs in one session")
    diff.add_argument("block", help="Newer command ID")
    diff.add_argument("--baseline", help="Older ID, default to a preceding success for the same command")
    context = action("context", "Read only selected evidence for analysis, without sending it to an Agent")
    context.add_argument("ids", nargs="+", metavar="BLOCK", help="1..8 original command IDs")
    events = action("timeline", "Read activity and handoffs, without key contents or tokens")
    events.add_argument("--after-event", type=int, default=0, help="Previous event cursor")
    mark = action("mark", "Bookmark an original output position in this local manager")
    mark.add_argument("offset", type=int, help="Offset of an output row")
    mark.add_argument("--remove", action="store_true", help="Remove only this bookmark")
    guide = action("guide", "Inspect a saved task or its frozen run with evidence, comparison and handoffs")
    source = guide.add_mutually_exclusive_group(required=True)
    source.add_argument("--workflow-id", help="Saved workflow ID")
    source.add_argument("--run-id", help="Original run ID")


async def dispatch(client, args):
    from .terminal_evidence import FIELDS

    if args.task or args.step_id or args.label:
        raise RemoteError("invalid_arguments", "查看终端记录无需创建远程任务步骤。")
    params = {key: getattr(args, key) for key in FIELDS[args.action] if getattr(args, key, None) is not None}
    return await client.call("terminal." + args.action, params)

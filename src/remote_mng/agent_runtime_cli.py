"""CLI bindings for the local Agent registry and reviewed, single-use invocations."""


def commands(parent, sub):
    def add(group, name, description):
        return sub(group, name, description, track_task=False, allow_abbrev=False)

    preview = add(parent, "preview", "Validate the parent of a custom Skill before connecting")
    preview.add_argument("--skill-dir", required=True)
    profile = add(parent, "profile", "Manage trusted local Agent programs independently of installed Skills")
    profiles = profile.add_subparsers(dest="verb", required=True)
    add(profiles, "list", "List programs, availability, default and verified modes")
    add(profiles, "inspect", "Inspect a local command without executing it").add_argument("command")
    for verb, help_text in (("probe", "Run a trusted program with --help to suggest invocation settings"),
                            ("save", "Trust and save a local program with the reviewed fingerprint")):
        item = add(profiles, verb, help_text)
        item.add_argument("command")
        item.add_argument("--fingerprint", required=True, help="Fingerprint from profile inspect")
        item.add_argument("--confirm", required=True, action="store_true", help="Confirm the program and its settings")
        item.add_argument("--cwd", help="Existing absolute working directory")
        item.add_argument("--env-name", action="append", dest="env_names", help="Variable name only, never its value")
        item.add_argument("--direct", action="store_true", help="Skip local shell configuration for a bare command")
        if verb == "save":
            item.add_argument("--id", help="Existing custom profile ID to edit")
            item.add_argument("--name")
            item.add_argument("--mode", choices=("interactive", "batch"))
            item.add_argument("--batch-args", help="Optional fixed args. Use {prompt} once or leave blank for stdin")
            item.add_argument("--interactive-args")
            item.add_argument("--output", choices=("auto", "json", "text"))
            item.add_argument("--timeout", type=int)
            item.add_argument("--set-default", action="store_true")
    for verb in ("default", "remove"):
        item = add(profiles, verb, "Select the default program" if verb == "default" else "Remove a custom binding")
        item.add_argument("id")
        item.add_argument("--confirm", required=True, action="store_true")

    run = add(parent, "run", "Preview, authorize and observe one local Agent invocation")
    runs = run.add_subparsers(dest="verb", required=True)
    plan = add(runs, "preview", "Review exact program, prompt and context without sending anything")
    plan.add_argument("intent", choices=("launch", "test", "create", "edit", "reuse", "failure", "terminal"))
    plan.add_argument("--profile", dest="profile_id", help="Use a specific profile instead of the selected default")
    plan.add_argument("--mode", choices=("interactive", "batch"))
    plan.add_argument("--goal")
    plan.add_argument("--context-stdin", action="store_true",
                       help="Read a JSON object with goal and refs from stdin instead of command arguments")
    plan.add_argument("--refs-file", help="JSON object of selected references, or - for stdin")
    start = add(runs, "start", "Launch only the reviewed preview. The program may send data and incur charges")
    start.add_argument("preview_id")
    start.add_argument("--request-id", required=True, help="Private request ID from preview, or - to read JSON with request_id from stdin")
    start.add_argument("--confirm", required=True, action="store_true", help="Confirm this specific invocation")
    add(runs, "list", "List recent local invocation statuses without prompts or output")
    lookup = add(runs, "lookup", "Recover by the original private request ID")
    source = lookup.add_mutually_exclusive_group(required=True)
    source.add_argument("request_id", nargs="?", help="Original private ID, or - for a JSON request_id from stdin")
    source.add_argument("--request-id-stdin", action="store_true",
                        help="Read a JSON request_id when the launcher cannot pass a bare hyphen")
    get = add(runs, "get", "Read status or use --owner for output, diagnosis and validated result")
    get.add_argument("id")
    get.add_argument("--owner", help="Private request ID, or - for a JSON owner from stdin")
    get.add_argument("--after", type=int, default=0, help="Output cursor for use with --owner")
    for verb, help_text in (
        ("send", "Send the approved prompt once when the CLI is ready"),
        ("input", "Send one explicitly authorized input to this local CLI"),
        ("resize", "Resize the active local CLI terminal"),
        ("finish", "Record a manually confirmed launch or result. Cannot pass a response test"),
        ("cancel", "Stop this local CLI. Already-sent data cannot be recalled"),
    ):
        item = add(runs, verb, help_text)
        item.add_argument("id")
        item.add_argument("--owner", required=True, help="Private request ID or - to read JSON with owner and optional data/text from stdin")
        if verb in {"finish", "input"}:
            item.add_argument("--confirm", required=True, action="store_true")
            item.add_argument("--file", required=verb == "input", help="UTF-8 text file, or - for stdin")
        if verb == "input":
            item.add_argument("--input-id", required=True, dest="request_id", help="Unique input ID, 16..96 letters, digits, _ or -")
        elif verb == "resize":
            item.add_argument("cols", type=int)
            item.add_argument("rows", type=int)


async def dispatch(client, args, read_text, read_json):
    fields = ("command", "fingerprint", "cwd", "env_names", "id", "name", "mode", "batch_args", "interactive_args",
              "output", "timeout", "set_default", "profile_id", "intent", "goal", "preview_id", "request_id", "after",
              "owner", "cols", "rows")
    params = {field: getattr(args, field) for field in fields if getattr(args, field, None) is not None}
    if getattr(args, "direct", False):
        params["use_shell"] = False
    if getattr(args, "confirm", False):
        params["confirmed"] = True
    if getattr(args, "context_stdin", False):
        if "goal" in params or getattr(args, "refs_file", None):
            raise ValueError("Do not combine --context-stdin with --goal or --refs-file")
        context = read_json("-")
        if context.keys() - {"goal", "refs"}:
            raise ValueError("Provide only goal and refs via stdin")
        params.update(context)
    if args.action == "run":
        private = "request_id" if args.verb in {"start", "lookup"} else "owner"
        if params.get(private) == "-" or getattr(args, "request_id_stdin", False):
            fields = {private}
            if getattr(args, "file", None) == "-":
                fields.add("data" if args.verb == "input" else "text")
            packet = read_json("-")
            if packet.keys() != fields or not all(isinstance(v, str) for v in packet.values()):
                raise ValueError("Invalid private input. Check the required fields for this action.")
            params.update(packet)
            if getattr(args, "file", None) == "-":
                return await client.call(f"agent.run.{args.verb}", params)
    if getattr(args, "refs_file", None):
        params["refs"] = read_json(args.refs_file)
    if getattr(args, "file", None):
        params["data" if args.verb == "input" else "text"] = read_text(args.file)
    return await client.call(f"agent.{args.action}.{args.verb}", params)

"""CLI authoring and installation stay local. Business actions go through the manager."""


REMOTE = {"list", "show", "run", "get", "cancel", "history"}


def commands(groups, sub):
    root = sub(groups, "extension", "Discover, run and develop extensions", track_task=False)
    actions = root.add_subparsers(dest="action", required=True)

    def command(name, help_text):
        return sub(actions, name, help_text, track_task=False)

    init = command("init", "Create a standalone extension project")
    init.add_argument("directory")
    init.add_argument("--id")
    init.add_argument("--template", choices=["action", "adapter", "transport"], default="action")
    init.add_argument("--runtime", choices=["python", "node", "declarative"], default="python")
    dev = command("dev", "Run a local project against optional fixtures without installing it")
    dev.add_argument("directory", nargs="?", default=".")
    dev.add_argument("--action", dest="capability")
    dev.add_argument("--fixture", help="Permission data as JSON, @file or -")
    dev.add_argument("--input", help="JSON object, @file or -")
    command("test", "Run extension-tests.json or a default smoke test").add_argument("directory", nargs="?", default=".")
    command("list", "Discover enabled actions and their schemas").add_argument("--contribution")
    command("show", "Inspect an installed extension").add_argument("id")
    run = command("run", "Run a trusted extension action and return a recoverable receipt")
    run.add_argument("capability", help="Extension ID and action, e.g. notes.echo")
    run.add_argument("--input", help="JSON object, @file or -")
    run.add_argument("--target")
    run.add_argument("--session", dest="session_id")
    run.add_argument("--expected-generation", dest="target_generation")
    run.add_argument("--expected-fingerprint", dest="target_config_fingerprint")
    run.add_argument("--task-id")
    run.add_argument("--operation-id")
    run.add_argument("--request-id", required=True)
    run.add_argument("--sha256", required=True, help="Use the digest returned by extension list or show")
    run.add_argument("--no-wait", action="store_true")
    get = command("get", "Read a previous receipt without replay")
    get.add_argument("request_id")
    get.add_argument("--wait", type=float, default=0)
    command("cancel", "Cancel the action with this request ID").add_argument("request_id")
    command("history", "Find the original request ID").add_argument("--limit", type=int, default=25)
    build = command("build", "Validate and package only declared files")
    build.add_argument("directory", nargs="?", default=".")
    build.add_argument("--out", help="Output directory")
    command("inspect", "Review a package without running it").add_argument("package")
    configure = command("configure", "Set declared non-secret options from a local JSON file")
    configure.add_argument("id")
    configure.add_argument("--file", required=True)
    install = command("install", "Install a trusted package after reviewing its digest and permissions")
    install.add_argument("package")
    install.add_argument("--sha256", required=True)
    install.add_argument("--grant", action="append", default=[])
    for key, text in {"enable": "Enable an approved extension", "disable": "Disable an extension",
                      "rollback": "Restore the previous approved version"}.items():
        command(key, text).add_argument("id")


def _json(value):
    import sys
    from pathlib import Path
    from .contract import MAX_MESSAGE, decode, require
    if value is None:
        return {}
    if value == "-":
        # The editor writes UTF-8. A frozen Windows program can inherit a different code page.
        raw = getattr(sys.stdin, "buffer", sys.stdin).read(MAX_MESSAGE + 1)
    elif value.startswith("@"):
        with Path(value[1:]).open("rb") as stream:
            raw = stream.read(MAX_MESSAGE + 1)
    else:
        raw = value
    require(len(raw) <= MAX_MESSAGE, "Extension data exceeds its size limit")
    data = decode(raw)
    require(isinstance(data, dict), "Use a JSON object")
    return data


async def remote(args, client):
    from ..errors import RemoteError
    action = args.action
    if action == "run":
        params = {"action": args.capability, "request_id": args.request_id, "sha256": args.sha256,
                  "input": _json(args.input),
                  "context": {k: getattr(args, k) for k in ("target", "session_id", "task_id", "operation_id",
                                       "target_generation", "target_config_fingerprint")
                              if getattr(args, k) is not None}}
        receipt = await client.call("extension.run", params)
        while not args.no_wait and receipt["state"] == "running":
            try:
                receipt = await client.call("extension.get", {"request_id": args.request_id, "wait": 10})
            except RemoteError as exc:
                details = {**exc.details, "request_id": args.request_id, "outcome": "unknown",
                           "advice": "Use extension get with the original request ID."}
                details.pop("business_input", None)
                raise RemoteError(exc.code, exc.message, details) from exc
        return receipt
    fields = {"list": ["contribution"], "show": ["id"], "get": ["request_id", "wait"],
              "cancel": ["request_id"], "history": ["limit"]}
    return await client.call("extension." + action, {k: getattr(args, k) for k in fields[action]})


async def local(args):
    from ..runtime import home_path
    from .packages import Package, build
    from .registry import Registry
    if args.action == "init":
        from .scaffold import init
        return init(args.directory, args.runtime, args.id, args.template)
    if args.action in ("dev", "test"):
        from .development import develop
        if args.action == "test":
            return await develop(args.directory, test=True)
        return await develop(args.directory, action=args.capability, data=_json(args.input), fixture=_json(args.fixture))
    if args.action == "build":
        return build(args.directory, args.out)
    if args.action == "inspect":
        return Package.from_path(args.package).describe()
    registry = Registry(home_path(args.home))
    if args.action == "configure":
        return registry.configure(args.id, _json("-" if args.file == "-" else "@" + args.file))
    if args.action == "install":
        return registry.install(args.package, args.sha256, args.grant)
    return registry.change(args.id, args.action)

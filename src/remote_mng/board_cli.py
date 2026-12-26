"""Native board commands. The UI is never required to create or observe a run."""
from . import board_actions as board
from .board_project import reject
from .workflow_cli import _file, _run_settings, _settings_options
from .workflow_definition import MAX_DEFINITION
from .workflow_package import parse_definition_json


def _project(parser, *, require_suite=False):
    parser.add_argument("--project", metavar="DIR", help="Defaults to the nearest project root")
    parser.add_argument("--suite", required=require_suite, help="Name of .remote-mng/NAME.json")


def _start(parser, *, batch=False, preflight=False):
    _project(parser)
    parser.add_argument("--target", action="append" if batch else "store", required=batch,
                        help="Bound board name. Repeat for a batch" if batch else "Bound board name")
    parser.add_argument("--artifact", help="Reviewed input file relative to the bound workspace")
    if batch:
        choice = parser.add_mutually_exclusive_group()
        choice.add_argument("--preview", action="store_true", help="Check every target without starting any board")
        choice.add_argument("--review-token", help="Require the exact order, devices, scripts and artifacts reviewed")
    else:
        parser.add_argument("--workflow", metavar="ID", help="Use a saved workflow with its local default environment")
        parser.add_argument("--environment", metavar="ID", help="Override that workflow's default for this run")
        if preflight:
            parser.add_argument("--deploy", action="store_true", help="Check a deployment-only suite")
            return
        parser.add_argument("--review-token", help="Pin the exact preflight, required for --workflow")
    parser.add_argument("--request-id", help="Stable submission ID for lost responses")
    parser.add_argument("--wait", type=float, default=60, metavar="SECONDS", help="Observe up to 60s by default, 0 returns immediately")


def commands(groups, projects, sub):
    _project(sub(projects, "context", "Read project suites and local board readiness without connecting"))
    init = sub(projects, "init", "Create a portable verification suite without saving any device bindings")
    _project(init, require_suite=True)
    origin = init.add_mutually_exclusive_group(required=True)
    origin.add_argument("--workflow", metavar="ID")
    origin.add_argument("--file", help="Reviewed workflow v2 definition")
    bind = sub(projects, "bind", "Preview a board binding. Repeat with the review token to save it locally")
    _project(bind, require_suite=True)
    bind.add_argument("--target", required=True)
    _settings_options(bind, allow_environment=False)
    bind.add_argument("--review-token")
    bind.add_argument("--default", action="store_true", help="Make this the default board for the suite")
    _start(sub(groups, "deploy", "Run a deployment-only suite and verify the running version"))
    root = sub(groups, "verify", "Run, recover and compare board verification with managed TI evidence")
    actions = root.add_subparsers(dest="action", required=True)
    _start(sub(actions, "preflight", "Check bindings, version gates and test configuration without dispatch"), preflight=True)
    _start(sub(actions, "run", "Run the bound board suite and return separate artifact, version and test evidence"))
    _start(sub(actions, "batch", "Preflight all selected boards, then verify and compare them in order"), batch=True)
    for action, text in (("report", "Review the full evidence and comparison with the last successful run"),
                         ("resume", "Observe the original run by ID without repeating any step"),
                         ("diagnose", "Locate the blocked or failing step and its original evidence"),
                         ("compare", "Compare two runs of the same verification suite")):
        parser = sub(actions, action, text)
        parser.add_argument("run_id", nargs="?")
        parser.add_argument("--request-id", help="Find the run by its original submission ID")
        parser.add_argument("--baseline", required=action == "compare")
        parser.add_argument("--wait", type=float, default=60 if action == "resume" else 0)
    learn = sub(actions, "learn", "Save a proven successful run as a new portable project suite")
    learn.add_argument("run_id")
    _project(learn, require_suite=True)
    export = sub(actions, "export", "Write a structured evidence report to a new local file")
    export.add_argument("run_id")
    export.add_argument("--output", required=True)
    release = sub(actions, "release", "After manual reconciliation release a board reservation without changing the verdict")
    release.add_argument("run_id")
    release.add_argument("--confirmed-request-id", required=True, help="Only after a human confirms that work has ended")


async def dispatch(client, args):
    if args.task or args.step_id or args.label:
        reject("invalid_arguments", "请使用验证请求编号查询上板验证。")
    call = client.call
    if args.group == "project":
        project = board.project_root(args.project)
        if args.action == "context":
            return await call("project.context", {"project": project, "suite": args.suite})
        if args.action == "init":
            definition = parse_definition_json(_file(args.file, MAX_DEFINITION)) if args.file else None
            return await board.save_recipe(call, project, args.suite, definition=definition, workflow=args.workflow)
        return await call("project.bind", {"project": project, "suite": args.suite, "target": args.target,
                          "settings": _run_settings(args), "review_token": args.review_token, "default": args.default})
    action = "deploy" if args.group == "deploy" else args.action
    if action in {"run", "deploy", "preflight"}:
        options = board.selection(args.project, args.suite, args.target, args.artifact, args.workflow, args.environment,
                                  "deploy" if action == "deploy" or getattr(args, "deploy", False) else "verify")
        if action == "preflight":
            return await call("verify.preflight", {"selection": options})
        return await board.execute(call, options, args.request_id, args.wait, args.review_token)
    if action == "batch":
        return await board.batch(call, args.project, args.suite, args.target, artifact=args.artifact,
                                 request_id=args.request_id, wait=args.wait, preview=args.preview,
                                 review_token=args.review_token)
    if action == "learn":
        return await board.save_recipe(call, args.project, args.suite, run_id=args.run_id)
    if action == "export":
        return await board.export(call, args.run_id, args.output)
    if action == "release":
        return await call("verify.release", {"run_id": args.run_id, "confirmed_request_id": args.confirmed_request_id})
    return await board.observe(call, args.run_id, request_id=args.request_id, wait=args.wait,
                               baseline=args.baseline, full=action in {"report", "compare", "diagnose"})

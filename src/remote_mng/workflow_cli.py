"""Local file handling for the workflow commands; execution belongs to the manager."""
from __future__ import annotations

import asyncio
import base64
import hashlib
from pathlib import Path
import sys
import tempfile
import time

from . import agent_actions
from .errors import RemoteError
from .workflow_definition import MAX_DEFINITION
from .workflow_package import MAX_PACKAGE, parse_definition_json, parse_workflow_json


def _group_commands(actions, sub):
    groups = sub(actions, "group", "Organize saved workflows into local groups")
    commands = groups.add_subparsers(dest="group_action", required=True)
    sub(commands, "list", "List groups and their current revision")
    for action, description in (
        ("create", "Create a group and optionally move one workflow into it"),
        ("rename", "Rename a group"),
        ("move", "Move a workflow to a group or Ungrouped"),
        ("dissolve", "Remove a group and return its workflows to Ungrouped"),
    ):
        command = sub(commands, action, description)
        if action in {"rename", "dissolve"}:
            command.add_argument("group_id", help="ID from workflow group list")
        if action in {"create", "rename"}:
            command.add_argument("name", help="Group name")
        if action == "create":
            command.add_argument("--workflow", dest="workflow_id", help="ID of the workflow to move into the new group")
        if action == "move":
            command.add_argument("workflow_id", help="ID from workflow list")
            destination = command.add_mutually_exclusive_group(required=True)
            destination.add_argument("--to", dest="group_id", metavar="GROUP_ID", help="ID from workflow group list")
            destination.add_argument("--ungrouped", dest="group_id", action="store_const", const=None,
                                     help="Remove group membership")
        command.add_argument("--revision", type=int, required=True, help="Reviewed revision from workflow group list")
        command.add_argument("--request-id", required=True, help="Stable ID for repeating this same change")


def _settings_options(command, *, allow_environment=True):
    selection = command.add_mutually_exclusive_group()
    selection.add_argument("--settings", metavar="FILE", help="Full run_settings JSON file, or - for standard input")
    if allow_environment:
        selection.add_argument("--environment", dest="environment_id", metavar="ENV_ID",
                               help="Use a named environment from workflow environment list")
    command.add_argument("--binding", action="append", default=[], metavar="ROLE=VALUE",
                         help="Select a device alias or project directory")
    command.add_argument("--expected-generation", action="append", default=[], metavar="ROLE=GENERATION",
                         help="Pin the reviewed device identity")
    command.add_argument("--path", action="append", default=[], metavar="STEP.FIELD=PATH",
                         help="Supply a step path in its own environment")


def _environment_commands(actions, sub):
    root = sub(actions, "environment", "Manage local named workflow settings without running steps")
    commands = root.add_subparsers(dest="environment_action", required=True)
    for action, description in (
        ("list", "Show local environments, default selection and list revision"),
        ("resolve", "Check identity and return run_settings for this environment"),
        ("save", "Save a new environment from reviewed settings or workflow defaults"),
        ("default", "Set or clear the default selection in the local console"),
        ("delete", "Remove a saved environment without deleting files or runs"),
    ):
        command = sub(commands, action, description)
        command.add_argument("id", help="Workflow ID")
        if action == "list":
            continue
        command.add_argument("--revision", type=int, required=True, help="Current workflow revision")
        if action in {"resolve", "delete"}:
            command.add_argument("environment_id", help="Environment ID from the list")
        if action == "resolve":
            command.add_argument("--review-only", action="store_true",
                                 help="Inspect even stale settings and check whether they can be reused after review")
            continue
        if action == "default":
            choice = command.add_mutually_exclusive_group(required=True)
            choice.add_argument("environment_id", nargs="?", help="Environment ID from the list")
            choice.add_argument("--clear", action="store_true", help="Return to the workflow's own bindings")
        if action == "save":
            command.add_argument("name", help="Unique name in this workflow")
            command.add_argument("--make-default", action="store_true")
            _settings_options(command, allow_environment=False)
        command.add_argument("--environment-revision", type=int, required=True,
                             help="Reviewed environment_revision from workflow environment list")
        command.add_argument("--request-id", required=True, help="Stable ID for this exact change")


def commands(groups, sub):
    root = sub(groups, "workflow", "Create, share and run the same workflows as the developer console")
    actions = root.add_subparsers(dest="action", required=True)
    sub(actions, "recent", "Find successful activities suitable for reuse without starting a run")
    delete = sub(actions, "delete", "Delete the reviewed workflow and local bindings, keeping run history")
    delete.add_argument("id")
    delete.add_argument("--revision", type=int, required=True)
    delete.add_argument("--request-id", required=True)
    draft = sub(actions, "draft", "Preview a reusable workflow from successful activity IDs, without saving or running")
    draft.add_argument("ids", nargs="+")
    draft.add_argument("--review-only", action="store_true",
                       help="Check each record independently and explain exclusions without building a draft")
    report = sub(actions, "report", "Compare recorded devices, build IDs, artifacts, test results and failure evidence")
    report.add_argument("run_id")
    report.add_argument("--baseline", help="Another run of this workflow; defaults to the last successful run")
    listing = sub(actions, "list", "List saved workflows")
    listing.add_argument("--limit", type=int, default=100)
    listing.add_argument("--offset", type=int, default=0)
    listing.add_argument("--summary", action="store_true", help="Include the latest receipt, locations and repeat eligibility")
    listing.add_argument("--query", help="Search workflow names, groups and devices")
    _group_commands(actions, sub)
    _environment_commands(actions, sub)
    get = sub(actions, "get", "Read a definition, its local bindings and current revision")
    get.add_argument("id")
    save = sub(actions, "save", "Save a workflow JSON file. Omit name on creation to assign a unique title")
    validate = sub(actions, "validate", "Validate a task definition without saving, connecting or running")
    for command in (save, validate):
        command.add_argument("--file", required=True, help="Definition JSON or '-' to read UTF-8 from stdin")
    change = sub(actions, "change-get", "Read the receipt of a library, group or environment mutation")
    change.add_argument("--request-id", required=True)
    change.add_argument("--scope", choices=("library", "environment", "group"), default="library")
    save.add_argument("--id", help="Existing workflow to edit")
    save.add_argument("--revision", type=int, help="Required when editing an existing workflow")
    save.add_argument("--request-id", required=True)
    save.add_argument("--binding", action="append", default=[], metavar="ROLE=VALUE", help="Bind a new workflow at creation")
    save.add_argument("--expected-generation", action="append", default=[], metavar="ROLE=GENERATION")
    bind = sub(actions, "bind", "Bind role names to your own device aliases and absolute project directories")
    bind.add_argument("id")
    bind.add_argument("--binding", action="append", metavar="ROLE=VALUE", required=True)
    bind.add_argument("--revision", type=int, required=True)
    bind.add_argument("--expected-generation", action="append", default=[], metavar="ROLE=GENERATION",
                      help="Pin the device identity reviewed using target environment")
    bind.add_argument("--request-id", help="Identify this same binding after a lost reply")
    export = sub(actions, "export", "Write a portable definition or bundle selected scripts")
    export.add_argument("id")
    export.add_argument("--revision", type=int, required=True)
    export.add_argument("--output", required=True, help="New .rmg-flow.json or .rmg-flow.zip file")
    export.add_argument("--script", action="append", default=[], help="Project-relative script to include (repeatable)")
    export.add_argument("--workspace-role", help="Source project role when the workflow has multiple projects")
    load = sub(actions, "import", "Preview a shared file; use --apply to save a separate copy")
    load.add_argument("file")
    load.add_argument("--apply", action="store_true")
    load.add_argument("--sha256", help="SHA-256 of the file you previewed")
    load.add_argument("--request-id", help="Stable import request, required with --apply")
    run = sub(actions, "run", "Start the reviewed workflow using default or one-run settings")
    run.add_argument("id")
    run.add_argument("--revision", required=True, type=int)
    run.add_argument("--request-id", required=True)
    run.add_argument("--repeat-from", help="Repeat a reviewed read-only check using its latest successful run ID")
    run.add_argument("--review-token", help="Preflight token required with one-run settings or managed tests")
    for command in (run, report):
        command.add_argument("--wait", action="store_true",
                             help="Return the evidence report at completion or when a decision is needed")
        command.add_argument("--wait-timeout", type=int, default=60)
    preview = sub(actions, "preflight", "Review locations, paths, version checks and managed tests before starting")
    preview.add_argument("id")
    preview.add_argument("--revision", required=True, type=int)
    config = sub(actions, "run-config", "Show the devices and path fields for a proposed run")
    config.add_argument("id")
    config.add_argument("--revision", required=True, type=int)
    for command in (run, preview, config):
        _settings_options(command)
    find = sub(actions, "request-get", "Find the original run after a lost submit response")
    find.add_argument("id")
    find.add_argument("--request-id", required=True)
    runs = sub(actions, "runs", "List workflow runs across CLI and console")
    runs.add_argument("--id", help="Restrict to a workflow")
    runs.add_argument("--limit", type=int, default=100)
    runs.add_argument("--offset", type=int, default=0)
    status = sub(actions, "status", "Read the original run and its step evidence")
    status.add_argument("run_id")
    status.add_argument("--wait", action="store_true")
    status.add_argument("--wait-timeout", type=int, default=60)
    approve = sub(actions, "approve", "Confirm a waiting manual step or apply the original managed test verdict")
    approve.add_argument("run_id")
    approve.add_argument("workflow_step", metavar="STEP_ID")
    approve.add_argument("--test-run-id", help="Apply the original verified test verdict and continue the unstarted suffix")
    choose = sub(actions, "select-file", "Choose one file produced by the original build without rebuilding")
    choose.add_argument("run_id")
    choose.add_argument("workflow_step", metavar="STEP_ID")
    choose.add_argument("--path", required=True, help="Exact path from this step's candidates")
    choose.add_argument("--expected-request-id", required=True, help="Original step resource.request_id")
    conflict = sub(actions, "resolve-conflict", "Keep the existing file and stop, or authorize one replacement and continue")
    conflict.add_argument("run_id")
    conflict.add_argument("workflow_step", metavar="STEP_ID")
    conflict.add_argument("--decision", required=True, choices=("keep", "overwrite"))
    conflict.add_argument("--conflict-id", required=True, help="Reviewed conflict.id from the waiting step")
    conflict.add_argument("--expected-request-id", required=True, help="Original step resource.request_id")
    retry = sub(actions, "retry", "Continue a failed sequential run from its reviewed failed attempt")
    retry.add_argument("run_id")
    retry.add_argument("workflow_step", metavar="STEP_ID")
    retry.add_argument("--expected-request-id", required=True, help="Request ID from retryable_step in workflow status")
    stop = sub(actions, "stop", "Stop dispatching further steps; consult the evidence for any active operation")
    stop.add_argument("run_id")


def _role_values(items):
    result = {}
    for item in items:
        role, separator, value = item.partition("=")
        if not separator or not role or role in result:
            raise RemoteError("invalid_arguments", "请使用「角色=值」，每项内的角色不能重复。")
        result[role] = value
    return result


def _run_settings(args):
    if args.settings is not None or getattr(args, "environment_id", None) is not None:
        if args.binding or args.path or args.expected_generation:
            raise RemoteError("invalid_arguments", "选择环境或完整配置后，请勿同时指定单项设备或路径。")
        if args.settings is None:
            return {}
        try:
            raw = _file(args.settings, MAX_DEFINITION, stdin=True)
        except (OSError, ValueError) as exc:
            raise RemoteError("invalid_arguments", "无法读取运行配置，请指定 UTF-8 JSON 文件或标准输入。") from exc
        settings = parse_workflow_json(raw)
        if not isinstance(settings, dict):
            raise RemoteError("invalid_arguments", "请提供 run_settings JSON 对象。")
        return settings
    bindings = _role_values(args.binding)
    paths = {}
    for item in args.path:
        key, separator, value = item.partition("=")
        step, dot, field = key.rpartition(".")
        if not separator or not dot or not step or not field or not value or field in paths.get(step, {}):
            raise RemoteError("invalid_arguments", "请使用「步骤.字段=路径」，每个路径字段只填一次。")
        paths.setdefault(step, {})[field] = value
    generations = _role_values(args.expected_generation)
    return {key: value for key, value in (
        ("bindings", bindings), ("paths", paths), ("expected_target_generations", generations),
    ) if value}


def _file(path, limit, *, stdin=False):
    if stdin and path == "-":
        raw = getattr(sys.stdin, "buffer", sys.stdin).read(limit + 1)
        if isinstance(raw, str):
            raw = raw.encode("utf-8")
    else:
        with Path(path).expanduser().open("rb") as stream:
            raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise RemoteError("workflow_file_too_large", "工作流文件超过大小限制。")
    return raw


def _export_file(output, result):
    raw = base64.b64decode(result["content_b64"], validate=True)
    if len(raw) != result["size"] or hashlib.sha256(raw).hexdigest() != result["sha256"]:
        raise RemoteError("workflow_digest_mismatch", "导出数据与管理器的校验不一致。")
    dest = Path(output).expanduser().absolute()
    if dest.exists() or dest.is_symlink():
        raise RemoteError("workflow_file_exists", "请为导出文件选择一个新名称。")
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        tmp.write_bytes(raw)
        from .file_transfer import publish_local
        publish_local(tmp, dest, overwrite=False)
    finally:
        tmp.unlink(missing_ok=True)
    return {**{k: v for k, v in result.items() if k != "content_b64"}, "path": str(dest)}


async def dispatch(client, args):
    if args.task or args.step_id or args.label:
        raise RemoteError("invalid_arguments", "工作流使用自己的运行和步骤编号。")
    action = args.action
    if action == "recent":
        return await client.call("workbench.recent", {})
    if action in {"run", "report", "status"} and args.wait and not 1 <= args.wait_timeout <= 86400:
        raise RemoteError("invalid_arguments", "等待时长应为 1 到 86400 秒。")
    if action == "draft":
        params = {"ids": args.ids}
        if args.review_only:
            params["review_only"] = True
        return await client.call("workbench.draft", params)
    if action == "report":
        return await agent_actions.workflow_report(client.call, args.run_id, args.baseline,
                                                   args.wait_timeout if args.wait else 0)
    params = {k: getattr(args, k) for k in ("id", "revision", "request_id", "run_id", "limit", "offset", "query")
              if getattr(args, k, None) is not None}
    if action == "list" and args.summary:
        params["summary"] = True
    if action == "environment":
        operation = args.environment_action
        if operation == "list":
            return await client.call("workflow.environments", params)
        if operation != "resolve":
            params["environment_revision"] = args.environment_revision
        elif args.review_only:
            params["review_only"] = True
        if operation == "save":
            params.update(name=args.name, make_default=args.make_default, run_settings=_run_settings(args))
        else:
            params["environment_id"] = args.environment_id
        return await client.call("workflow.environment-" + operation, params)
    if action == "group":
        operation = args.group_action
        if operation == "list":
            return await client.call("workflow.groups", {})
        params = {"expected_revision": args.revision, "request_id": args.request_id}
        if operation in {"create", "rename"}:
            params["name"] = args.name
        if operation in {"rename", "move", "dissolve"}:
            params["group_id"] = args.group_id
        if operation in {"create", "move"} and args.workflow_id is not None:
            params["workflow_id"] = args.workflow_id
        return await client.call("workflow.group-" + operation, params)
    elif action == "change-get":
        params["scope"] = args.scope
    elif action in {"save", "validate"}:
        if action == "save" and bool(args.id) != bool(args.revision):
            raise RemoteError("invalid_arguments", "修改工作流时同时提供 --id 和 --revision。")
        if action == "save" and (args.binding or args.expected_generation):
            params["bindings"] = _role_values(args.binding)
            params["expected_target_generations"] = _role_values(args.expected_generation)
        params["definition"] = parse_definition_json(_file(args.file, MAX_DEFINITION, stdin=True),
                                                     draft=action == "validate" or not args.id)
    elif action == "bind":
        params["bindings"] = _role_values(args.binding)
        if args.expected_generation:
            params["expected_target_generations"] = _role_values(args.expected_generation)
    elif action in {"run-config", "preflight", "run"}:
        settings = _run_settings(args)
        if args.environment_id is not None:
            params["environment_id"] = args.environment_id
        if settings:
            params["run_settings"] = settings
        if action == "run" and args.repeat_from is not None:
            params["repeat_from"] = args.repeat_from
        if action == "run" and args.review_token is not None:
            params["review_token"] = args.review_token
    elif action == "export":
        result = await client.call("workflow.export", {**params, "scripts": args.script,
                                                       "workspace_role": args.workspace_role})
        return _export_file(args.output, result)
    elif action == "import":
        raw = _file(args.file, MAX_PACKAGE)
        params = {"content_b64": base64.b64encode(raw).decode("ascii")}
        if not args.apply:
            return await client.call("workflow.import-preview", params)
        if not args.request_id or not args.sha256:
            raise RemoteError("invalid_arguments", "先预览文件，再提供 --sha256 和 --request-id 导入。")
        params.update(sha256=args.sha256, request_id=args.request_id)
    elif action in {"approve", "retry", "select-file", "resolve-conflict"}:
        params["step_id"] = args.workflow_step
        if action != "approve":
            params["expected_request_id"] = args.expected_request_id
        elif args.test_run_id is not None:
            params["test_run_id"] = args.test_run_id
        if action == "select-file":
            params["path"] = args.path
        elif action == "resolve-conflict":
            params.update(conflict_id=args.conflict_id, decision=args.decision)
    if action == "run":
        return await agent_actions.workflow_run(client.call, params, args.wait_timeout if args.wait else 0)
    result = await client.call("workflow." + action, params)
    if action == "status" and args.wait:
        deadline = time.monotonic() + args.wait_timeout
        while result["state"] == "running":
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {**result, "wait_timed_out": True}
            await asyncio.sleep(min(0.4, remaining))
            result = await client.call("workflow.status", params)
    return result

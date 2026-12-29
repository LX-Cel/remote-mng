"""Execute an already approved workflow step in its bound environment."""

from __future__ import annotations

import asyncio
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

from .errors import RemoteError
from .file_transfer import local_transfer_path, publish_local
from .redact import Redactor, target_secrets
from .runtime import external_environment
from .runtime import wait_process_exit
from .process_ownership import capture_descendants, signal_process
from .update_ownership import process_stamp
from .workflow_package import open_project_file
from .workflow_files import WorkflowFiles, local_environment_path
from .workflow_diagnostics import command_lines, command_logs
from .workflow_testing import execute_test
from .session_identity import request_actor
from .start_requests import parameters_hash


_REFERENCE = re.compile(r"\{\{\s*(roles\.([\w-]+)|steps\.([\w-]+)\.output)\s*\}\}")
_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:+-]{0,127}")
# A reference in a command occupies a whole argument. Restrict that command to
# a simple invocation so shell nesting cannot change the quoting context.
_ARGUMENT = re.compile(
    r"(?:\"\{\{[^{}]+\}\}\"|'\{\{[^{}]+\}\}'|\{\{[^{}]+\}\}|"
    r"[a-zA-Z0-9_./:@%+=,-]+|'[^'\\`\r\n]*'|\"[^\"\\$`\r\n]*\")(?=\s|$)"
)


def invalid(message, *, field=None):
    details = {"business_input": "not_sent"}
    if field:
        details["field"] = field
    return RemoteError("invalid_workflow_step", message, details)


def project_path(root, relative):
    if not isinstance(relative, str) or not relative or "\x00" in relative:
        raise invalid("请输入项目内的相对路径。")
    path = Path(relative)
    if path.is_absolute() or path.drive or path.anchor or ".." in path.parts or "\\" in relative:
        raise invalid("步骤文件和工作目录必须位于绑定的项目目录内。")
    return local_transfer_path(Path(root) / path)


def directory_identity(path):
    try:
        path = local_transfer_path(path)
        info = path.stat()
    except (OSError, ValueError) as exc:
        raise invalid("找不到绑定的项目目录。") from exc
    if not stat.S_ISDIR(info.st_mode):
        raise invalid("请选择现有的本机项目目录。")
    return [info.st_dev, info.st_ino]


def _file_stamp(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def snapshot_file(source, dest, *, native=False, expected=None, publish=False, overwrite=False,
                  expected_destination_sha256=None):
    """Copy exactly the regular file opened and reject changes during the copy."""
    digest = hashlib.sha256()
    if not publish:
        dest.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    size = 0
    writer = tempfile.NamedTemporaryFile(dir=dest.parent, delete=False)
    temporary = Path(writer.name)
    try:
        with writer:
            with (open_project_file(source, portable=False) if native else open_project_file(source)) as reader:
                while chunk := reader.read(1024 * 1024):
                    writer.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
        if expected is not None and expected != digest.hexdigest():
            raise invalid("文件内容与本次记录的 SHA-256 不一致，请核对来源。")
        if publish:
            guard = {"expected_destination_sha256": expected_destination_sha256} if expected_destination_sha256 else {}
            publish_local(temporary, dest, overwrite, **guard)
        else:
            os.replace(temporary, dest)
    finally:
        temporary.unlink(missing_ok=True)
    return {"sha256": digest.hexdigest(), "bytes": size}


def _result(state="succeeded", output="", **evidence):
    return {"state": state, "output": output, "evidence": evidence}


def _version_id(store, record, result):
    """Check the untrimmed stdout. A cleaned display excerpt cannot establish a version."""
    proof = result["evidence"]
    value = result["output"]
    if (proof.get("exit_code") != 0 or proof.get("output_truncated") or proof.get("stderr_truncated")
            or not _VERSION.fullmatch(value) or value.lower() in {"unknown", "none", "null", "undefined"}):
        return None
    raw = store.read(record["resource"]["operation_id"], "stdout", 0, 131)
    if (raw["gap"] or raw["log_truncated"] or not raw["eof"] or raw["state"] != "succeeded"
            or raw["data"] not in (value, value + "\n", value + "\r\n")
            or raw["next_offset"] != proof["stream_sizes"]["stdout"]):
        return None
    return value


def _checked_command(lines, powershell, env, marker):
    """Require every command to be reached, preserving shell state and the final exit code."""
    if powershell:
        env["RMG_WORKFLOW_COMMAND_LINES"] = "\n".join(lines)
        return """$rmgLineNumber=0; $rmgComplete=$false; $rmgExitCode=1
$rmgReceiptPath=$env:RMG_WORKFLOW_LINE_RECEIPT
try {
    $rmgLines=@($env:RMG_WORKFLOW_COMMAND_LINES -split "\\n")
    foreach ($rmgLine in $rmgLines) {
        $rmgLineNumber++
        $rmgComplete=$rmgLineNumber -eq $rmgLines.Count
        if ([string]::IsNullOrWhiteSpace($rmgLine)) { continue }
        $global:LASTEXITCODE=0
        . ([ScriptBlock]::Create($rmgLine))
        if (-not $? -or $LASTEXITCODE -ne 0) {
            $rmgComplete=$false
            if ($LASTEXITCODE) { $rmgExitCode=$LASTEXITCODE }
            exit $rmgExitCode
        }
    }
    $rmgComplete=$true
} catch {
    $rmgComplete=$false
    [Console]::Error.WriteLine($_.Exception.Message)
    exit $rmgExitCode
} finally {
    try {
        $rmgReceipt=[IO.File]::Open($rmgReceiptPath, 'CreateNew', 'Write', 'None')
        try {
            $rmgBytes=[Text.Encoding]::ASCII.GetBytes([string]$rmgLineNumber)
            $rmgReceipt.Write($rmgBytes, 0, $rmgBytes.Length)
        } finally { $rmgReceipt.Dispose() }
    } catch { }
    if (-not $rmgComplete) {
        [Console]::Error.WriteLine("Command line $rmgLineNumber failed or stopped early.")
    }
}"""
    entries = " ".join(shlex.quote(line) for line in lines)
    # fd 3 forwards stdout unchanged. The separate completion receipt detects an
    # early "exit 0" or "exec", which otherwise masks an unexecuted readiness check.
    return f"""(
_rmg_complete=$(
    {{
        _rmg_n=0
        for _rmg_line in {entries}; do
            _rmg_n=$((_rmg_n+1))
            printf ' %s' "$_rmg_n" >&4
            eval "$_rmg_line" 3>&- 4>&-
            _rmg_rc=$?
            [ "$_rmg_rc" -eq 0 ] || exit "$_rmg_rc"
        done
    }} 4>&1 >&3
)
_rmg_rc=$?
_rmg_last=${{_rmg_complete##* }}
if [ "$_rmg_last" != "{len(lines)}" ] && [ "$_rmg_rc" -eq 0 ]; then _rmg_rc=1; fi
if [ "$_rmg_rc" -ne 0 ]; then
    printf '\\nCommand line %s failed (exit %s). [rmg:{marker}]\\n' "$_rmg_last" "$_rmg_rc" >&2
fi
exit "$_rmg_rc"
) 3>&1"""


def _interpreter(script_path):
    suffix = script_path.suffix.lower()
    if suffix == ".ps1":
        found = shutil.which("pwsh") or shutil.which("powershell")
        if found:
            return [found, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(script_path)]
    elif suffix == ".py":
        found = (
            (shutil.which("python") or shutil.which("python3"))
            if getattr(sys, "frozen", False)
            else sys.executable
        )
        if found:
            return [found, str(script_path)]
    else:
        with script_path.open("r", encoding="utf-8-sig") as f:
            shebang = f.readline(256).strip()
        shell = "bash" if suffix == ".bash" or "bash" in shebang else "sh"
        found = shutil.which(shell)
        if found:
            return [found, str(script_path)]
    raise invalid("本机构建环境缺少脚本解释器，请使用合适的管理器环境。")


async def _stop_local_process(process):
    """End this owned process group, including Windows interpreter launchers."""
    if os.name != "nt":
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        return
    # The transport keeps the original process handle alive. This handle and
    # its returncode bind cleanup to the process we actually launched.
    if process.returncode is None:
        try:
            identity = {"pid": process.pid, "started": process_stamp(process.pid)}
            children = await asyncio.to_thread(capture_descendants, identity)
            for child in reversed(children):
                if process_stamp(child["pid"]) == child["started"]:
                    await asyncio.to_thread(signal_process, child, force=True)
            if process.returncode is None:
                await asyncio.to_thread(signal_process, identity, force=True)
            for child in children:
                await wait_process_exit(child["pid"], timeout=3)
        except (OSError, RemoteError):
            if process.returncode is None:
                process.kill()


class StepExecutor:
    def __init__(self, manager, run, context, directory, checkpoint, workspace_locks):
        self.manager = manager
        self.run = run
        self.context = context
        self.directory = directory
        self.checkpoint = checkpoint
        self.tokens = {}
        self.workspace_locks = workspace_locks
        self.files = WorkflowFiles(self, snapshot_file)

    def _workspace(self, role):
        root = Path(self.context["bindings"][role])
        if directory_identity(root) != self.context["workspaces"].get(role):
            raise invalid("绑定的项目目录已被移动或替换。")
        return root

    def _target(self, role):
        target = self.context["bindings"][role]
        identity = self.context["devices"][role]
        self.manager.target_check_binding(
            target, identity["target_generation"], identity["target_config_fingerprint"]
        )
        return target

    def _value(self, match):
        if match[2]:
            return self.context["bindings"][match[2]]
        step = next(s for s in self.run["steps"] if s["id"] == match[3])
        if step["state"] != "succeeded" or step.get("evidence", {}).get("output_truncated"):
            raise invalid("上游没有可引用的完整输出，请先核实该步骤。")
        return step["output"]

    def _text(self, text):
        length = len(text)

        def bounded(match):
            nonlocal length
            value = self._value(match)
            length += len(value) - len(match[0])
            if length > 16384:
                raise invalid("步骤引用的文本过长，请使用文件或原操作日志。")
            return value

        return _REFERENCE.sub(bounded, text)

    def redact_error(self, spec, exc):
        if spec["role"] in self.context["devices"]:
            try:
                target = self.manager.config.target(self.context["bindings"][spec["role"]])
            except RemoteError:
                pass
            else:
                return Redactor(target_secrets(target)).structured(exc.as_dict())
        return exc.as_dict()

    def _command(self, spec, powershell=False, marker=None):
        # Values received from devices never become executable shell text.
        env = {}

        text = spec["action"]
        if spec.get("command_mode") == "checked":
            lines = [self._command_line(line, env, powershell) for line in command_lines(text)]
            return _checked_command(lines, powershell, env, marker), env
        return self._command_line(text, env, powershell), env

    def _command_line(self, text, env, powershell):
        def parameter(match):
            key = f"RMG_WORKFLOW_VALUE_{len(env)}"
            env[key] = self._value(match)
            return f'"$env:{key}"' if powershell else '"${' + key + '}"'

        if not _REFERENCE.search(text):
            return text
        args = []
        tail = text.strip()
        while tail:
            token = _ARGUMENT.match(tail)
            if not token or "\n" in text or "\r" in text:
                raise invalid("含引用的命令请使用单行、独立参数。复杂命令可以写入脚本。")
            word = token[0]
            reference = _REFERENCE.fullmatch(word.strip("'\""))
            if reference:
                if not args:
                    raise invalid("设备输出和绑定位置只能作为参数，请填写固定的命令名称。")
                word = parameter(reference)
            elif "{{" in word:
                raise invalid("请将引用作为独立的命令参数。")
            args.append(word)
            tail = tail[token.end() :].lstrip()
        return " ".join(args)

    def _mark(self, record, **resource):
        record.setdefault("resource", {}).update(resource)
        self.checkpoint()

    def remember_start(self, record, role, purpose, kind, request, params, **fields):
        requests = record["resource"].get("original_requests", {})
        intent = {"kind": kind, "request_id": request, "target": self._target(role),
                  "target_generation": self.context["devices"][role]["target_generation"],
                  "owner": request_actor(), "start_parameters_hash": parameters_hash(params), **fields}
        self._mark(record, original_requests={**requests, purpose: intent})
        return intent

    def blocked_reason(self):
        if self.run.get("stop_requested"):
            return "stop_requested"
        if any(step["state"] == "unknown" for step in self.run["steps"]):
            return "prior_result_unknown"
        return None

    def _skip_before_dispatch(self):
        reason = self.blocked_reason()
        if reason:
            return {"state": "skipped", "reason": reason, "evidence": {"business_input": "not_sent"}}
        return None

    def _script(self, relative):
        path = project_path(self.directory / "scripts", relative)
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != self.context["scripts"].get(
            relative
        ):
            raise invalid("本次脚本快照已变化或不可用，请核对来源。")
        return path

    async def execute(self, spec, record):
        if skipped := self._skip_before_dispatch():
            return skipped
        source = spec.get("verify_version_from")
        if not (source or spec.get("capture_version")):
            return await self._execute_step(spec, record)
        check = {}
        if source:
            origin = next(s for s in self.run["steps"] if s["id"] == source)
            expected = origin.get("evidence", {}).get("version_id")
            if origin["state"] != "succeeded" or not expected or origin.get("output") != expected:
                return _result("failed", reason="version_source_unavailable", version_source=source)
            check.update(version_source=source, expected_version=expected)
        result = await self._execute_step(spec, record)
        evidence = result["evidence"]
        evidence.update(check)
        if result["state"] != "succeeded":
            return result
        value = _version_id(self.manager.store, record, result)
        if not value:
            return _result("failed", **evidence, reason="version_invalid")
        evidence["version_id"] = value
        if source:
            evidence["version_matched"] = value == check["expected_version"]
            if not evidence["version_matched"]:
                result["state"] = "failed"
                evidence["reason"] = "version_mismatch"
        return result

    async def _execute_step(self, spec, record):
        if spec.get("from_role"):
            return await self.files.transfer(spec, record)
        kind = spec["kind"]
        if kind == "local":
            workspace = self._workspace(spec["role"])
            lock = self.workspace_locks.setdefault(workspace, asyncio.Lock())
            async with lock:
                if skipped := self._skip_before_dispatch():
                    return skipped
                if spec.get("produces"):
                    return await self.files.produce(spec, record, lambda: self._local(spec, record, self._workspace(spec["role"])))
                return await self._local(spec, record, self._workspace(spec["role"]))
        if kind == "extension":
            from .extensions.workflow import execute
            return await execute(self, spec, record)
        if kind == "report":
            counts = {s["id"]: s["state"] for s in self.run["steps"] if s["id"] in spec["needs"]}
            return _result(output=self._text(spec.get("action", "")), predecessors=counts)
        target = self._target(spec["role"])
        self._mark(record, target=target)
        if spec.get("produces"):
            return await self.files.produce(spec, record, lambda: self._device_command(spec, record, self._target(spec["role"])))
        if kind == "transfer":
            return await self._upload(spec, record, target)
        if kind == "session":
            return await self._session(spec, record, target)
        if kind == "test":
            return await execute_test(self, spec, record, target)
        return await self._device_command(spec, record, target)

    async def select_file(self, spec, record, path):
        return await self.files.select_file(spec, record, path)

    async def _device_command(self, spec, record, target):
        marker = secrets.token_hex(12) if spec.get("command_mode") == "checked" else None
        if spec.get("script"):
            command = self._script(spec["script"]).read_text(encoding="utf-8-sig")
            env = {}
        else:
            command, env = self._command(spec, marker=marker)
        cwd = self._text(spec["cwd"]) if spec.get("cwd") else None
        if cwd:
            self._mark(record, cwd=cwd)
        timeout = spec.get("timeout", 60)
        if spec["kind"] == "job":
            return await self._job(spec, record, target, command, env, cwd, timeout)
        self.remember_start(record, spec["role"], "command", "exec", record["resource"]["request_id"], [command, cwd, env, timeout])
        op = await self.manager.exec_start(
            target, command, cwd=cwd, env=env, timeout=timeout, request_id=record["resource"]["request_id"]
        )
        done = await self._operation(record, op)
        output, evidence = command_logs(self.manager.store, done["id"], failed=done["state"] != "succeeded", marker=marker)
        return _result(
            done["state"],
            output,
            **evidence,
            exit_code=done.get("result", {}).get("exit_code"),
            error=done.get("error"),
        )

    async def _operation(self, record, op, key="operation_id"):
        self._mark(record, **{key: op["id"]})
        while op["state"] in {"running", "pending"}:
            op = await self.manager.operation_wait(op["id"])
        return op

    async def _local(self, spec, record, workspace):
        cwd = (local_environment_path(workspace, spec.get("cwd") or ".")
               if self.context["definition"]["version"] >= 2 else project_path(workspace, spec.get("cwd") or "."))
        self._mark(record, cwd=str(cwd))
        if not cwd.is_dir():
            raise invalid(f"本地步骤的工作目录不存在：{cwd}", field="cwd")
        artifact = project_path(workspace, spec["artifact"]) if spec.get("artifact") else None
        previous = _file_stamp(artifact.lstat()) if artifact and artifact.exists() else None
        use_ps = os.name == "nt"
        env = external_environment()
        checked = spec.get("command_mode") == "checked"
        marker = secrets.token_hex(12) if checked else None
        line_file = self.directory / ("line-" + record["resource"]["request_id"])
        if spec.get("script"):
            argv = _interpreter(self._script(spec["script"]))
            if spec["script"].lower().endswith(".py"):
                env.pop("PYTHONSAFEPATH", None)  # Allow explicit script siblings to be imported.
        else:
            command, values = self._command(spec, use_ps, marker)
            env.update(values)
            if use_ps:
                if checked:
                    self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
                    env["RMG_WORKFLOW_LINE_RECEIPT"] = str(line_file)
                shell = shutil.which("pwsh") or shutil.which("powershell")
                if not shell:
                    raise invalid("找不到本机 PowerShell 解释器。")
                argv = [
                    shell,
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
                    + command
                    + "\nif($null -ne $LASTEXITCODE){exit $LASTEXITCODE}",
                ]
            else:
                argv = ["/bin/sh", "-c", command]
        rid = record["resource"]["request_id"]
        self.manager.store.put(
            {"id": rid, "kind": "workflow_local", "state": "running", "run_id": self.run["id"],
             "request_id": rid, "created_by": self.run.get("continued_by") or self.run.get("created_by")}
        )
        self._mark(record, operation_id=rid)
        credentials = []
        for role in self.context["devices"]:
            credentials.extend(target_secrets(self.manager.config.target(self.context["bindings"][role])))
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                creationflags=subprocess.CREATE_NO_WINDOW if use_ps else 0,
                start_new_session=not use_ps,
            )
        except OSError as exc:
            self.manager.store.update(rid, state="failed")
            raise invalid("本地步骤无法启动，请核对项目、解释器和脚本。") from exc
        self._mark(record, pid=proc.pid)

        async def drain(reader, stream):
            from codecs import getincrementaldecoder

            decoder = getincrementaldecoder("utf-8")(errors="replace")
            redactor = Redactor(credentials)
            while chunk := await reader.read(32768):
                self.manager.store.append(rid, redactor.feed(decoder.decode(chunk)), stream)
            self.manager.store.append(rid, redactor.feed(decoder.decode(b"", final=True), final=True), stream)

        readers = asyncio.gather(drain(proc.stdout, "stdout"), drain(proc.stderr, "stderr"))
        try:
            async with asyncio.timeout(spec.get("timeout", 3600)):
                await asyncio.shield(readers)
                await proc.wait()
        except (TimeoutError, asyncio.CancelledError) as exc:
            await _stop_local_process(proc)
            # Descendants can retain inherited handles, particularly on Windows.
            # Do not claim that they, or their side effects, were cancelled.
            for pipe in (proc.stdout, proc.stderr):
                pipe._transport.close()
            await asyncio.gather(readers, proc.wait(), return_exceptions=True)
            self.manager.store.update(rid, state="unknown")
            if isinstance(exc, TimeoutError):
                raise RemoteError(
                    "workflow_step_timeout",
                    "本地步骤超时，请查看原运行的日志和产物。",
                    {"outcome": "unknown"},
                ) from exc
            raise
        exit_code = proc.returncode
        failed_line = None
        reached = None
        if checked and use_ps:
            line_count = len(command_lines(spec["action"]))
            try:
                with open_project_file(line_file) as stream:
                    value = stream.read(8)
                if value.isdigit() and 1 <= int(value) <= line_count:
                    reached = int(value)
                    # An explicit PowerShell exit unwinds finally without exposing
                    # its code there. Preserve its actual nonzero process status.
                    if exit_code == 0 and reached < line_count:
                        exit_code = 1
                    if exit_code != 0:
                        failed_line = reached
            except (OSError, RemoteError):
                pass
            if exit_code == 0 and reached is None:
                # A missing receipt cannot distinguish a completed block from
                # an early "exit 0". Do not dispatch the next business step.
                self.manager.store.update(rid, state="unknown", result={"exit_code": exit_code})
                output, evidence = command_logs(self.manager.store, rid, failed=True)
                return _result("unknown", output, exit_code=exit_code, reason="line_receipt_unconfirmed", **evidence)
        state = "succeeded" if exit_code == 0 else "failed"
        self.manager.store.update(rid, state=state, result={"exit_code": exit_code})
        output, evidence = command_logs(self.manager.store, rid, failed=state == "failed", marker=marker)
        evidence["exit_code"] = exit_code
        if failed_line is not None:
            evidence["failed_line"] = failed_line
        if artifact and state == "succeeded":
            if not artifact.is_file() or previous == _file_stamp(artifact.lstat()):
                return _result("failed", reason="artifact_not_created_or_updated", command_completed=True, **evidence)
            frozen = self.directory / "artifacts" / ("step-" + spec["id"])
            evidence.update(await asyncio.to_thread(snapshot_file, artifact, frozen))
            evidence.update(artifact=spec["artifact"], workspace=spec["role"], output_truncated=False)
            output = spec["artifact"]
        return _result(state, output, **evidence)

    async def _upload(self, spec, record, target):
        workspace = self._workspace(spec["workspace"])
        source = self._text(spec["source"])
        dest = self._text(spec["destination"])
        self._mark(record, source_location=str(workspace), source_path=source,
                   destination_location=target, destination_path=dest)
        if (
            not dest.startswith("/")
            or ".." in PurePosixPath(dest).parts
            or any(ch in dest for ch in "\x00\r\n")
        ):
            raise invalid("传输目标必须是远端绝对路径。")
        match = _REFERENCE.fullmatch(spec["source"])
        if match and match[3]:
            upstream = next(s for s in self.run["steps"] if s["id"] == match[3])
            proof = upstream.get("evidence", {})
            project = spec["workspace"]
            legacy_file = proof.get("artifact") == source and proof.get("workspace") == project
            native_file = proof.get("produced_file") == source and proof.get("file_role") == project
            if not (legacy_file or native_file) or not proof.get("sha256"):
                raise invalid("请选择相同项目中已确认的本轮构建产物。")
            source_path = self.directory / "artifacts" / ("step-" + match[3])
            expected = proof["sha256"]
        elif spec["source"] in self.context["scripts"]:
            source_path = self._script(spec["source"])
            expected = self.context["scripts"][spec["source"]]
        else:
            source_path = project_path(workspace, source)
            if not source_path.is_file():
                raise invalid(f"找不到要传输的源文件：{source_path}", field="source")
            expected = self.context.get("verification", {}).get("artifacts", {}).get(spec["id"])
        staged = self.directory / "uploads" / record["resource"]["request_id"]
        try:
            receipt = await asyncio.to_thread(snapshot_file, source_path, staged)
        except (RemoteError, OSError):
            if skipped := self._skip_before_dispatch():
                return skipped
            raise
        if skipped := self._skip_before_dispatch():
            return skipped
        if expected and receipt["sha256"] != expected:
            raise invalid("本次文件快照已变化，请核对产物或脚本。")
        return await self.files.deliver(spec, record, staged, receipt)

    async def _job(self, spec, record, target, command, env, cwd, timeout):
        job_id = record["resource"]["request_id"]
        self._mark(record, job_id=job_id)
        end = time.monotonic() + timeout
        result = await self.manager.job_start(target, command, cwd=cwd, env=env, job_id=job_id)
        self._mark(record, operation_id=result["operation_id"])
        rechecked_reason = None
        while (remaining := end - time.monotonic()) > 0:
            if result["state"] in {"running", "pending"}:
                await asyncio.sleep(min(1, remaining / 2))
            elif (
                result["state"] == "unknown"
                and result.get("job_id") == job_id
                and result.get("reason") in {"missing_exit_record", "process_identity_changed"}
                and rechecked_reason is None
            ):
                # Older Helper v1 could observe the PID disappearing just after
                # checking the terminal receipt. Inspect only this accepted ID.
                rechecked_reason = result["reason"]
            else:
                break
            try:
                self._target(spec["role"])
                async with asyncio.timeout(max(0, end - time.monotonic())):
                    result = await self.manager.job_status(target, job_id)
            except TimeoutError:
                return _result(
                    "unknown", job_id, reason="workflow_step_timeout", prior_reason=rechecked_reason
                )
            except RemoteError as exc:
                # Submission was accepted. A rejected observation cannot undo it.
                return _result("unknown", job_id, reason=exc.code, prior_reason=rechecked_reason)
        state = result["state"] if result["state"] in ("succeeded", "failed") else "unknown"
        reason = result.get("reason")
        if result["state"] in {"running", "pending"}:
            reason = "workflow_step_timeout"
        return _result(
            state, job_id, exit_code=result.get("exit_code"), reason=reason, prior_reason=rechecked_reason
        )

    async def _session(self, spec, record, target):
        if spec.get("session_from"):
            previous = next(s for s in self.run["steps"] if s["id"] == spec["session_from"])
            sid = previous.get("resource", {}).get("session_id")
            if previous.get("resource", {}).get("target") != target or sid not in self.tokens:
                raise invalid("原会话不可继续，请查阅原终端记录。")
        else:
            open_request = record["resource"]["request_id"] + "-open"
            self._mark(record, open_request_id=open_request)
            self.remember_start(record, spec["role"], "session", "session", open_request, [None, None, "agent", None])
            opened = await self.manager.session_open(target, request_id=open_request)
            sid = opened["id"]
            self.tokens[sid] = opened["control_token"]
        self._mark(record, session_id=sid)
        if skipped := self._skip_before_dispatch():
            return skipped
        self._target(spec["role"])
        self._mark(record, operation_id=self.manager.step_record_id(sid, record["resource"]["request_id"]))
        result = await self.manager.session_step(
            sid,
            spec["action"],
            self.tokens[sid],
            record["resource"]["request_id"],
            spec["expect"],
            timeout=spec.get("timeout", 30),
        )
        return _result(
            result["state"],
            sid,
            matched=bool(result.get("observation", {}).get("matched")),
            expected=spec["expect"],
            reason=result.get("reason"),
        )

    async def release_sessions(self):
        for sid, token in self.tokens.items():
            try:
                await self.manager.session_release(sid, token)
            except RemoteError:
                # Disconnection or an explicit takeover already ended our ownership.
                pass
        self.tokens.clear()

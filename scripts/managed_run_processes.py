"""Check for work still using a test fixture, including detached managers."""
import json
import os
from pathlib import Path
import stat
import subprocess

from managed_run import ManagedRun, recover


def _fixture_processes(scratch):
    if os.name == "nt":
        shell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        command = ("$ErrorActionPreference = 'Stop'; [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); "
                   "Get-CimInstance Win32_Process | Select-Object ProcessId,CommandLine,ExecutablePath")
        output = subprocess.check_output(
            [str(shell), "-NoProfile", "-NonInteractive", "-Command",
             command + " | ConvertTo-Json -Compress"],
            timeout=15, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        rows = json.loads(output.decode("utf-8"))
        for row in [rows] if isinstance(rows, dict) else rows:
            fields = (row.get("CommandLine"), row.get("ExecutablePath"))
            if row["ProcessId"] != os.getpid() and any(
                os.path.normcase(str(scratch)) in os.path.normcase(value) for value in fields if value
            ):
                return True
        return False

    prefix = os.fsencode(scratch)
    for proc in Path("/proc").iterdir():
        if not proc.name.isdecimal() or int(proc.name) == os.getpid():
            continue
        try:
            if prefix in (proc / "cmdline").read_bytes() or (proc / "cwd").resolve(strict=True).is_relative_to(scratch):
                return True
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    return False


def _held(path, identity):
    # Probe the existing lock without truncating, creating, or removing it.
    with path.open("rb") as handle:
        info = os.fstat(handle.fileno())
        if (info.st_dev, info.st_ino) != (identity.st_dev, identity.st_ino):
            return True
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
    return False


def _fixture_locks(scratch):
    def raise_error(error):
        raise error

    for folder, dirs, files in os.walk(scratch, onerror=raise_error):
        folder = Path(folder)
        for name in list(dirs):
            info = (folder / name).lstat()
            if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                dirs.remove(name)
        names = {"daemon.lock", "startup.lock"} if folder.name == "runtime" else {"worker.lock"} if folder.name == "updates" else ()
        for name in names:
            if name not in files:
                continue
            path = folder / name
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                return True
            if _held(path, info):
                return True
    return False


def fixture_idle(scratch):
    """Report affirmative exit evidence before a caller seals cleanup."""
    info = scratch.lstat()
    if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    return not (_fixture_processes(scratch) or _fixture_locks(scratch))


def record_completion(run, outcome):
    """Persist that the fixture driver returned and its evidence was saved."""
    with (run.evidence / "driver-complete.json").open("x", encoding="utf-8") as handle:
        json.dump({"outcome": outcome}, handle)
        handle.flush()
        os.fsync(handle.fileno())


def recover_tests(root, kind, *, preview=False):
    rows = recover(root, kind=kind, preview=preview)
    for row in rows:
        if row.get("reason") != "unfinished":
            continue
        try:
            with ManagedRun.open(root, row["run_id"], kind=kind) as run:
                marker = run.evidence / "driver-complete.json"
                info = marker.lstat()
                if (not stat.S_ISREG(info.st_mode) or info.st_size > 4096 or info.st_nlink != 1
                        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    continue
                outcome = json.loads(marker.read_text(encoding="utf-8"))["outcome"]
                if not isinstance(outcome, str) or not fixture_idle(run.scratch):
                    continue
                if preview:
                    row["reason"] = "driver-completed-fixture-idle"
                else:
                    finished = run.finish(outcome=outcome)
                    row.clear()
                    row.update(finished)
        except FileNotFoundError:
            continue
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            row.update(state="skipped", reason="fixture-not-verified", errors=[str(exc)])
    return rows

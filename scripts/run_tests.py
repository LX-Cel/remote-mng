"""Run checkout tests with per-run fixtures and persistent validation evidence."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import redirect_stderr, redirect_stdout
import json
import os
from pathlib import Path
import sys

import pytest

from managed_run import ManagedRun
from managed_run_processes import fixture_idle, record_completion, recover_tests
from remote_mng.process_ownership import capture_descendants, process_identity
from remote_mng.runtime import wait_process_exit


class TestLog:
    def __init__(self, console, log):
        self.console = console
        self.log = log

    def write(self, text):
        self.log.write(text)
        self.log.flush()
        return self.console.write(text)

    def flush(self):
        self.log.flush()
        self.console.flush()

    def __getattr__(self, name):
        return getattr(self.console, name)


async def _workers_exited(owner):
    # On Windows the inventory can briefly include the inspection shell or
    # its console host even after that command has returned.
    workers = capture_descendants(owner)
    return all(await asyncio.gather(*(wait_process_exit(worker["pid"], timeout=2) for worker in workers)))


def run_tests(root, arguments, *, preview=False):
    with ManagedRun.create(root, "pytest") as run:
        print(f"Test evidence: {run.evidence}", flush=True)
        owner = process_identity(os.getpid())
        arguments = [
            *arguments,
            f"--basetemp={run.scratch / 'pytest'}",
            f"--junitxml={run.evidence / 'results.xml'}",
            "-o", f"cache_dir={run.scratch / 'cache'}",
        ]
        with (run.evidence / "pytest.log").open("w", encoding="utf-8", errors="backslashreplace") as log:
            with redirect_stdout(TestLog(sys.stdout, log)), redirect_stderr(TestLog(sys.stderr, log)):
                exit_code = int(pytest.main(arguments))

        # A normal test failure also runs pytest's teardown. If a process is
        # still present, or process observation fails, retain its fixtures.
        outcome = "passed" if exit_code == 0 else "interrupted" if exit_code == 2 else "failed"
        (run.evidence / "result.json").write_text(
            json.dumps({"outcome": outcome, "exit_code": exit_code}, indent=2) + "\n", encoding="utf-8",
        )
        try:
            record_completion(run, outcome)
            safe_to_clean = owner is not None and asyncio.run(_workers_exited(owner)) and fixture_idle(run.scratch)
        except Exception as exc:
            # Runner accounts can restrict process observation.
            print(f"Could not verify test process exit: {exc}", file=sys.stderr)
            safe_to_clean = False
        if safe_to_clean:
            try:
                print(json.dumps(run.finish(outcome=outcome, preview=preview), ensure_ascii=True))
            except (OSError, ValueError) as exc:
                print(f"Cleanup deferred: {exc}", file=sys.stderr)
        else:
            print(f"Cleanup deferred: a test process may still be active. {run.directory}", file=sys.stderr)
        return exit_code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--cleanup-preview", action="store_true", help="Plan cleanup without deleting fixtures")
    parser.add_argument("--recover-only", action="store_true", help="Resume previously verified test cleanup")
    options, pytest_args = parser.parse_known_args(argv)
    if pytest_args[:1] == ["--"]:
        pytest_args = pytest_args[1:]
    if options.recover_only and pytest_args:
        parser.error("--recover-only does not take pytest arguments")
    root = Path(__file__).resolve().parents[1]
    for summary in recover_tests(root, "pytest", preview=options.cleanup_preview):
        if summary["state"] != "already-clean":
            print(json.dumps(summary, ensure_ascii=True))
    if options.recover_only:
        return 0
    return run_tests(root, pytest_args, preview=options.cleanup_preview)


if __name__ == "__main__":
    raise SystemExit(main())

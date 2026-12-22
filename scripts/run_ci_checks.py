"""Run the full suite or an explicit release file list with isolated test evidence."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys


# Each Git Bash invocation starts native PowerShell. Keep those isolated
# file-based suites independent of the core suite on hosted Windows runners.
WINDOWS_GROUPS = (
    ("tests/test_skill_update.py",),
    ("tests/test_skill_files.py",),
    ("tests/test_skill_prepare.py", "tests/test_skill_release.py"),
)


def suites(files):
    if os.name != "nt":
        return [files]
    isolated = {path for group in WINDOWS_GROUPS for path in group}
    default = ([path for path in files if path not in isolated] if files else
               [f"--ignore={path}" for path in sorted(isolated)])
    groups = [[path for path in group if not files or path in files] for group in WINDOWS_GROUPS]
    return [group for group in [default, *groups] if group]


def run(group):
    runner = Path(__file__).with_name("run_tests.py")
    return subprocess.run([sys.executable, str(runner), "-q", "--durations=5", *group]).returncode


def main(files):
    groups = suites(files)
    with ThreadPoolExecutor(max_workers=len(groups)) as workers:
        codes = list(workers.map(run, groups))
    for group, code in zip(groups, codes):
        print("CI checks", group or ["all"], "exit", code, flush=True)
    return int(any(codes))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

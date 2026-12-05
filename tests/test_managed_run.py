"""A run can remove only its verified scratch after saving its evidence."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


@pytest.fixture
def managed_run(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import managed_run
    return managed_run


def test_preview_and_success_preserve_evidence(managed_run, tmp_path):
    with managed_run.ManagedRun.create(tmp_path, "pytest") as run:
        (run.evidence / "screen.png").write_bytes(b"screenshot")
        (run.evidence / "session.webm").write_bytes(b"recording")
        (run.scratch / "unexpected-report.json").write_text("{}", encoding="utf-8")
        package = run.scratch / "package.zip"
        package.write_bytes(b"build")
        result = run.finish(outcome="passed", preview=True)
        assert result["state"] == "preview"
        assert result["targets"] == ["scratch/package.zip"]
        assert result["preserved"] == ["scratch/unexpected-report.json"]
        assert result["candidate_bytes"] == 5
        assert package.read_bytes() == b"build"
        assert managed_run.recover(tmp_path, preview=True)[0]["reason"] == "active"
        receipt = (run.directory / "run.json").read_bytes()

    assert managed_run.recover(tmp_path, preview=True)[0] == result
    assert (run.directory / "run.json").read_bytes() == receipt
    assert package.exists()
    rows = managed_run.recover(tmp_path)
    assert rows[0]["state"] == "cleaned"
    assert rows[0]["removed_bytes"] == 5
    assert isinstance(rows[0]["disk_delta_bytes"], int)
    assert managed_run.recover(tmp_path)[0]["state"] == "already-clean"
    assert not package.exists()
    assert (run.evidence / "screen.png").read_bytes() == b"screenshot"
    assert (run.evidence / "session.webm").read_bytes() == b"recording"
    assert (run.scratch / "unexpected-report.json").exists()


def test_abrupt_exit_retries_only_durable_ready_run(managed_run, tmp_path):
    scripts = Path(managed_run.__file__).parent
    source = """
import os, sys
from pathlib import Path
from managed_run import ManagedRun
with ManagedRun.create(Path(sys.argv[1]), "pytest") as run:
    (run.evidence / "result.json").write_text("{}", encoding="utf-8")
    (run.scratch / "package.zip").write_bytes(b"build")
    if sys.argv[2] == "ready":
        run.finish(outcome="interrupted", preview=True)
    print(run.directory.name, flush=True)
    os._exit(23)
"""
    environment = {**os.environ, "PYTHONPATH": str(scripts)}
    ids = {}
    for state in ("ready", "running"):
        result = subprocess.run(
            [sys.executable, "-c", source, str(tmp_path), state],
            capture_output=True, text=True, timeout=20, env=environment,
        )
        assert result.returncode == 23, result.stderr
        ids[state] = result.stdout.strip()
    rows = {row["run_id"]: row for row in managed_run.recover(tmp_path)}
    assert rows[ids["ready"]]["state"] == "cleaned"
    assert rows[ids["running"]]["reason"] == "unfinished"
    with managed_run.ManagedRun.open(tmp_path, ids["running"], kind="pytest") as incomplete:
        assert (incomplete.scratch / "package.zip").exists()
        assert (incomplete.evidence / "result.json").exists()
        # Reentry is explicit when the caller has independently verified exit.
        assert incomplete.finish(outcome="interrupted")["state"] == "cleaned"


def test_failed_cleanup_retries_and_preserves_outcome(managed_run, tmp_path, monkeypatch):
    with managed_run.ManagedRun.create(tmp_path, "pytest") as run:
        (run.evidence / "test.log").write_text("original pytest failure", encoding="utf-8")
        (run.scratch / "file.zip").write_bytes(b"temporary")
        real = shutil.rmtree

        def fail_delete(path):
            assert path == run.scratch
            raise PermissionError("simulated open file")

        with monkeypatch.context() as patch:
            patch.setattr(managed_run.shutil, "rmtree", fail_delete)
            result = run.finish(outcome="failed")
        assert managed_run.shutil.rmtree is real
        assert result["state"] == "partial"
        assert result["outcome"] == "failed"
    result = managed_run.recover(tmp_path)[0]
    assert result["state"] == "cleaned"
    assert result["outcome"] == "failed"
    assert (run.evidence / "test.log").read_text(encoding="utf-8") == "original pytest failure"


def test_changed_evidence_blocks_retry(managed_run, tmp_path):
    with managed_run.ManagedRun.create(tmp_path, "source-worker") as run:
        evidence = run.evidence / "screenshot.png"
        evidence.write_bytes(b"before")
        build = run.scratch / "build.zip"
        build.write_bytes(b"build")
        run.finish(outcome="passed", preview=True)
    evidence.write_bytes(b"changed evidence")
    result = managed_run.recover(tmp_path, kind="source-worker")[0]
    assert result["state"] == "skipped"
    assert result["reason"] == "evidence-changed"
    assert build.exists()


def test_worktree_isolation_and_copied_receipt(managed_run, tmp_path):
    first = tmp_path / "worktree-a"
    second = tmp_path / "worktree-b"
    first.mkdir()
    second.mkdir()
    with managed_run.ManagedRun.create(first, "pytest") as a, managed_run.ManagedRun.create(second, "pytest") as b:
        (a.scratch / "build.zip").write_bytes(b"first")
        (b.scratch / "build.zip").write_bytes(b"second")
        a.finish(outcome="passed", preview=True)
        b.finish(outcome="passed", preview=True)
    copied = b.directory.parent / a.directory.name
    shutil.copytree(a.directory, copied)
    first_rows = managed_run.recover(first)
    assert first_rows[0]["state"] == "cleaned"
    assert (b.scratch / "build.zip").read_bytes() == b"second"
    second_rows = {row["run_id"]: row for row in managed_run.recover(second, preview=True)}
    assert second_rows[a.directory.name]["reason"] == "unsafe"
    assert (copied / "scratch/build.zip").read_bytes() == b"first"
    assert second_rows[b.directory.name]["state"] == "preview"


def test_reparse_point_in_scratch_is_preserved_without_traversal(managed_run, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "keep"
    target.write_bytes(b"protected")
    with managed_run.ManagedRun.create(tmp_path, "pytest") as run:
        fixture = run.scratch / "fixture"
        fixture.mkdir()
        alias = fixture / "outside-copy"
        if os.name == "nt":
            environment = {**os.environ, "RMG_TEST_JUNCTION": str(alias), "RMG_TEST_JUNCTION_TARGET": str(outside)}
            subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                 "New-Item -ItemType Junction -Path $env:RMG_TEST_JUNCTION "
                 "-Target $env:RMG_TEST_JUNCTION_TARGET -ErrorAction Stop | Out-Null"],
                check=True, capture_output=True, env=environment, timeout=20,
            )
        else:
            alias.symlink_to(outside, target_is_directory=True)
        (fixture / "some.zip").write_bytes(b"build")
        (run.evidence / "screenshot.png").write_bytes(b"screen")
        preview = run.finish(outcome="failed", preview=True)
        assert preview["targets"] == ["scratch/fixture/some.zip"]
        assert preview["preserved"] == ["scratch/fixture/outside-copy"]
        assert (fixture / "some.zip").exists()
        summary = run.finish(outcome="failed")
        assert summary["state"] == "cleaned"
        assert target.read_bytes() == b"protected"
        assert alias.exists()
        assert not (fixture / "some.zip").exists()
        assert (run.evidence / "screenshot.png").read_bytes() == b"screen"
        receipt = json.loads((run.directory / "run.json").read_text(encoding="utf-8"))
        assert receipt["cleanup"] == {
            "candidate_bytes": 5, "removed_bytes": 5, "target_count": 1, "preserved_count": 1, "error_count": 0,
            **{key: summary[key] for key in ("free_before", "free_after", "disk_delta_bytes")},
        }


def test_wrong_run_identity_cannot_redirect_scratch(managed_run, tmp_path):
    with managed_run.ManagedRun.create(tmp_path, "pytest") as run:
        original = run.scratch.rename(run.directory / "original")
        run.scratch.mkdir()
        target = run.scratch / "keep"
        target.write_text("different directory", encoding="utf-8")
        assert run.finish(outcome="failed")["reason"] == "unsafe"
        assert target.read_text(encoding="utf-8") == "different directory"
        assert original.exists()
        receipt = json.loads((run.directory / "run.json").read_text(encoding="utf-8"))
        assert receipt["state"] == "ready"


def test_live_fixture_process_and_manager_lock_prevent_cleanup(managed_run, tmp_path):
    from filelock import FileLock
    from managed_run_processes import fixture_idle

    with managed_run.ManagedRun.create(tmp_path, "pytest") as run:
        runtime = run.scratch / "example/runtime"
        runtime.mkdir(parents=True)
        with FileLock(str(runtime / "daemon.lock"), timeout=0):
            assert not fixture_idle(run.scratch)
        assert fixture_idle(run.scratch)

        worker = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(40)", str(runtime)],
            **({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
               else {"start_new_session": True}),
        )
        try:
            assert not fixture_idle(run.scratch)
        finally:
            worker.terminate()
            worker.wait(timeout=15)
        assert fixture_idle(run.scratch)


def test_next_run_reclaims_completed_driver_after_delayed_exit(managed_run, tmp_path):
    from managed_run_processes import record_completion, recover_tests
    with managed_run.ManagedRun.create(tmp_path, "pytest") as run:
        evidence = run.evidence / "acceptance.json"
        evidence.write_text('{"outcome":"failed"}', encoding="utf-8")
        package = run.scratch / "temporary.zip"
        package.write_bytes(b"fixture archive")
        record_completion(run, "failed")

    preview = recover_tests(tmp_path, "pytest", preview=True)[0]
    assert preview["reason"] == "driver-completed-fixture-idle"
    assert package.is_file()
    result = recover_tests(tmp_path, "pytest")[0]
    assert result["state"] == "cleaned"
    assert result["outcome"] == "failed"
    assert evidence.is_file()
    assert not package.exists()

"""Own, preview, and reclaim one completed development run's scratch files.

Callers write evidence and confirm their workers exited before finishing a run.
The cleanup receipt makes a failed or interrupted deletion safe to retry.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import stat
from uuid import uuid4

_ID = re.compile(r"[0-9a-f]{32}\Z")
_KIND = re.compile(r"[a-z][a-z0-9-]{0,39}\Z")
_RECORD = "run.json"
_LOCK = "run.lock"
_PROTECTED_DIRS = {
    ".git", "acceptance", "captures", "evidence", "logs", "recordings", "reports", "results", "screenshots",
}
_PROTECTED_EXTENSIONS = {
    ".apng", ".avif", ".bmp", ".flac", ".gif", ".har", ".heic", ".ico", ".jpeg", ".jpg", ".log",
    ".jsonl", ".m4v", ".mkv", ".mov", ".mp3", ".mp4", ".ndjson", ".oga", ".ogg", ".ogv", ".pdf", ".png",
    ".sarif", ".sha256", ".sha256sum", ".srt", ".tif", ".tiff", ".trx", ".vtt", ".wav", ".webm", ".webp", ".wmv",
}
_PROOF_NAME = re.compile(
    r"(?:^|[._ -])(?:acceptance|audit|captures?|evidence|junit|proof|receipts?|recordings?|reports?|results?|"
    r"screenshots?|transcripts?|verification)(?:$|[._ -])|(?:^|[._ -])v?0\.10\.4(?:$|[._ -])",
    re.IGNORECASE,
)


class _UnsafeRun(ValueError):
    pass


class _RunBusy(OSError):
    pass


def _plain(path, *, directory=None):
    info = path.lstat()
    if (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode))
        or directory is not None and stat.S_ISDIR(info.st_mode) != directory
    ):
        raise _UnsafeRun(f"Unexpected file type or redirection at {path}")
    return info


def _check_directory(path):
    for part in (*reversed(path.parents), path):
        _plain(part, directory=True)
    if path.resolve(strict=True) != path:
        raise _UnsafeRun(f"Unexpected resolved path for {path}")


def _identity(info):
    return [info.st_dev, info.st_ino]


def _root_paths(root):
    root = Path(os.path.abspath(root))
    _check_directory(root)
    return root, root / ".test-state" / "managed-runs"


def _read_record(path):
    info = _plain(path, directory=False)
    if info.st_nlink != 1:
        raise _UnsafeRun(f"Unexpected linked receipt at {path}")
    with path.open("r", encoding="utf-8") as file:
        if _identity(os.fstat(file.fileno())) != _identity(info):
            raise _UnsafeRun(f"Receipt changed while opening {path}")
        return json.load(file)


def _write_record(directory, data):
    temporary = directory / f".run-{uuid4().hex}.json"
    try:
        with temporary.open("x", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(directory / _RECORD)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def _locked(directory):
    path = directory / _LOCK
    info = _plain(path, directory=False)
    if info.st_nlink != 1 or info.st_size != 1:
        raise _UnsafeRun(f"Unexpected lock file at {path}")
    with path.open("rb") as file:
        if _identity(os.fstat(file.fileno())) != _identity(info):
            raise _UnsafeRun(f"Lock changed while opening {path}")
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise _RunBusy(str(exc)) from exc
        # Closing the descriptor releases the lock on both platforms.
        yield


def _protected(path, directory):
    return (
        path.name.lower() in _PROTECTED_DIRS
        or _PROOF_NAME.search(path.name)
        or not directory and path.suffix.lower() in _PROTECTED_EXTENSIONS
    )


@dataclass
class _Target:
    path: Path
    identity: list[int]
    directory: bool
    size: int


def _inventory(path, info, targets, preserved):
    since = len(targets)
    kept = len(preserved)
    for child in sorted(path.iterdir()):
        try:
            child_info = _plain(child)
        except _UnsafeRun:
            # A test may deliberately create a link, socket, or other special
            # fixture. Keep it opaque and prevent recursive removal above it.
            preserved.append(child)
            continue
        if child_info.st_dev != info.st_dev:
            preserved.append(child)
            continue
        directory = stat.S_ISDIR(child_info.st_mode)
        if _protected(child, directory):
            preserved.append(child)
        elif directory:
            _inventory(child, child_info, targets, preserved)
        else:
            targets.append(_Target(child, _identity(child_info), False, child_info.st_size))
    if kept == len(preserved):
        size = sum(item.size for item in targets[since:])
        targets[since:] = [_Target(path, _identity(info), True, size)]


def _snapshot_evidence(root):
    files = {}
    for current, directories, names in os.walk(root, onerror=_raise):
        current = Path(current)
        for name in directories:
            _plain(current / name, directory=True)
        for name in names:
            file = current / name
            metadata = _plain(file, directory=False)
            files[file.relative_to(root).as_posix()] = [metadata.st_size, metadata.st_mtime_ns]
    return files


def _raise(error):
    raise error


def _free(path):
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


class ManagedRun:
    """A unique scratch and evidence directory owned by one worktree."""

    def __init__(self, root, directory, record):
        self.root = root
        self.directory = directory
        self.scratch = directory / "scratch"
        self.evidence = directory / "evidence"
        self._record = record
        self._active = True

    @classmethod
    @contextmanager
    def create(cls, root, kind):
        if not _KIND.fullmatch(kind):
            raise ValueError("Expected a managed run kind")
        root, parent = _root_paths(root)
        for directory in (parent.parent, parent):
            directory.mkdir(exist_ok=True)
            _check_directory(directory)
        run_id = uuid4().hex
        directory = parent / run_id
        directory.mkdir()
        _check_directory(directory)
        (directory / _LOCK).write_bytes(b"\0")
        with _locked(directory):
            scratch, evidence = directory / "scratch", directory / "evidence"
            scratch.mkdir()
            evidence.mkdir()
            record = {
                "format": 1, "run_id": run_id, "kind": kind, "worktree": str(root),
                "worktree_identity": _identity(_plain(root, directory=True)),
                "directory_identity": _identity(_plain(directory, directory=True)),
                "scratch_identity": _identity(_plain(scratch, directory=True)),
                "evidence_identity": _identity(_plain(evidence, directory=True)),
                "state": "running",
            }
            _write_record(directory, record)
            run = cls(root, directory, record)
            try:
                yield run
            finally:
                run._active = False

    @classmethod
    @contextmanager
    def open(cls, root, run_id, *, kind=None):
        """Lock an exact existing run for caller-verified recovery."""
        if not isinstance(run_id, str) or not _ID.fullmatch(run_id):
            raise ValueError("Expected an exact managed run ID")
        root, parent = _root_paths(root)
        directory = parent / run_id
        _check_directory(directory)
        with _locked(directory):
            record = _read_record(directory / _RECORD)
            if (
                not isinstance(record, dict)
                or record.get("format") != 1
                or record.get("run_id") != run_id
                or record.get("worktree") != str(root)
                or record.get("worktree_identity") != _identity(_plain(root, directory=True))
                or record.get("directory_identity") != _identity(_plain(directory, directory=True))
                or not isinstance(record.get("kind"), str)
                or not _KIND.fullmatch(record["kind"])
                or record.get("state") not in {"running", "ready", "complete"}
                or kind is not None and record["kind"] != kind
            ):
                raise _UnsafeRun(f"Run ownership or state did not match {directory}")
            run = cls(root, directory, record)
            run._matches_owned_directory(run.evidence, "evidence_identity")
            try:
                run._matches_owned_directory(run.scratch, "scratch_identity")
            except FileNotFoundError:
                if record["state"] == "running":
                    raise
            try:
                yield run
            finally:
                run._active = False

    def _matches_owned_directory(self, path, key):
        _check_directory(path)
        info = _plain(path, directory=True)
        if self._record.get(key) != _identity(info):
            raise _UnsafeRun(f"Managed directory was replaced at {path}")
        return info

    def _summary(self, state, **values):
        return {
            "run_id": self._record["run_id"], "kind": self._record["kind"],
            "outcome": self._record.get("outcome"), "state": state,
            "evidence": str(self.evidence), "targets": [], "preserved": [],
            "candidate_bytes": 0, "removed_bytes": 0,
            "free_before": None, "free_after": None, "disk_delta_bytes": None,
            "errors": [], **values,
        }

    def _save(self, **values):
        self._matches_owned_directory(self.directory, "directory_identity")
        record = {**self._record, **values}
        _write_record(self.directory, record)
        self._record = record

    def finish(self, *, outcome, preview=False):
        """Seal evidence after workloads exit, then reclaim this run's scratch."""
        if not self._active:
            raise RuntimeError("The managed run must be locked")
        if self._record["state"] == "running":
            self._matches_owned_directory(self.evidence, "evidence_identity")
            self._save(state="ready", outcome=outcome, saved_evidence=_snapshot_evidence(self.evidence))
        return self._cleanup(preview=preview)

    def _cleanup(self, *, preview):
        if self._record["state"] == "running":
            return self._summary("skipped", reason="unfinished")
        if self._record["state"] == "complete":
            return self._summary("already-clean", preserved=self._record.get("preserved", []))
        targets, preserved = [], []
        try:
            self._matches_owned_directory(self.evidence, "evidence_identity")
            evidence = _snapshot_evidence(self.evidence)
            if any(evidence.get(name) != value for name, value in self._record["saved_evidence"].items()):
                return self._summary("skipped", reason="evidence-changed")
            try:
                info = self._matches_owned_directory(self.scratch, "scratch_identity")
            except FileNotFoundError:
                pass
            else:
                _inventory(self.scratch, info, targets, preserved)
        except (OSError, _UnsafeRun, KeyError, AttributeError) as exc:
            return self._summary("skipped", reason="unsafe", errors=[str(exc)])
        listed = [item.path.relative_to(self.directory).as_posix() for item in targets]
        kept = [path.relative_to(self.directory).as_posix() for path in preserved]
        total = sum(item.size for item in targets)
        summary = self._summary("preview" if preview else "cleaned",
                                targets=listed, preserved=kept, candidate_bytes=total)
        if preview:
            return summary
        before = _free(self.root)
        for item in targets:
            try:
                self._remove(item)
                summary["removed_bytes"] += item.size
            except (OSError, _UnsafeRun) as exc:
                summary["errors"].append(str(exc))
        after = _free(self.root)
        summary.update(free_before=before, free_after=after,
                       disk_delta_bytes=after - before if after is not None and before is not None else None)
        cleanup = {key: summary[key] for key in (
            "candidate_bytes", "removed_bytes", "free_before", "free_after", "disk_delta_bytes",
        )}
        cleanup.update(target_count=len(targets), preserved_count=len(kept), error_count=len(summary["errors"]))
        if summary["errors"]:
            summary["state"] = "partial"
            self._save(cleanup=cleanup)
        else:
            self._save(state="complete", preserved=kept, cleanup=cleanup)
        return summary

    def _remove(self, target):
        if not target.path.is_relative_to(self.scratch):
            raise _UnsafeRun(f"Target escapes this run's scratch area at {target.path}")
        self._matches_owned_directory(self.scratch, "scratch_identity")
        _check_directory(target.path.parent)
        info = _plain(target.path, directory=target.directory)
        if target.identity != _identity(info):
            raise _UnsafeRun(f"Target changed before deletion at {target.path}")
        if target.directory:
            shutil.rmtree(target.path)
        else:
            target.path.unlink()


def recover(root, *, preview=False, kind=None):
    """Retry ready runs under this worktree; preview leaves files untouched."""
    root, parent = _root_paths(root)
    try:
        _check_directory(parent)
    except FileNotFoundError:
        return []
    rows = []
    for directory in sorted(parent.iterdir()):
        if not _ID.fullmatch(directory.name):
            continue
        try:
            with ManagedRun.open(root, directory.name) as run:
                if kind is None or run._record["kind"] == kind:
                    rows.append(run._cleanup(preview=preview))
        except (OSError, ValueError) as exc:
            rows.append({
                "run_id": directory.name, "state": "skipped",
                "reason": "active" if isinstance(exc, _RunBusy) else "unsafe",
                "errors": [str(exc)],
            })
    return rows

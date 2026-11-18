"""Bounded update receipts and verification of the durable job identities they protect."""
from __future__ import annotations

from contextlib import closing
import io
import json
import os
import re
import shutil
import sqlite3
import time
import uuid

from . import distribution as dist
from .errors import RemoteError


RECEIPT_LIMIT = 2 * 1024 * 1024
RECOVERY_STATES = {"failed", "interrupted", "blocked"}
_SHARING_DELAYS = (0.01, 0.025, 0.05, 0.1, 0.2, 0.4)
_CHUNK = 64 * 1024
_LEGACY_ARRAY = re.compile(rb'(?<!\\)"job_references"\s*:\s*\[')


def _publish_receipt(temporary, path):
    # Windows readers can briefly hold the previous receipt without delete
    # sharing. Keep the fully flushed candidate and retry only its rename.
    for delay in _SHARING_DELAYS:
        try:
            os.replace(temporary, path)
            return
        except OSError as exc:
            if os.name != "nt" or getattr(exc, "winerror", None) not in (5, 32):
                raise
            time.sleep(delay)
    os.replace(temporary, path)


def write_receipt(path, record):
    dist._json(path, record, max_bytes=RECEIPT_LIMIT, replace=_publish_receipt)


def open_update_record(path):
    """Open one snapshot, retrying transient Windows sharing conflicts."""
    for delay in (*_SHARING_DELAYS, 0):
        try:
            dist._safe_path(path)
            return path.open("rb")
        except PermissionError as exc:
            # CPython's Windows CRT open can report EACCES without a winerror.
            if os.name != "nt" or not delay or getattr(exc, "winerror", None) not in (None, 5, 32, 33):
                raise
            time.sleep(delay)


def _legacy_array(stream, visit):
    """Read one flat identity at a time, leaving the trailing JSON for the envelope."""
    decoder = json.JSONDecoder()
    buf, pos, count = "", 0, 0

    def refill():
        nonlocal buf, pos
        tail = stream.read(_CHUNK)
        if not tail:
            raise ValueError("incomplete reference array")
        buf, pos = buf[pos:] + tail, 0

    def peek():
        nonlocal pos
        while True:
            while pos < len(buf) and buf[pos] in " \n\r\t":
                pos += 1
            if pos < len(buf):
                return buf[pos]
            refill()

    if peek() != "]":
        while True:
            if peek() != "{":
                raise ValueError("expected a job reference")
            while True:
                try:
                    ref, end = decoder.raw_decode(buf, pos)
                    break
                except json.JSONDecodeError:
                    if len(buf) - pos >= _CHUNK:
                        raise ValueError("invalid or oversized job reference") from None
                    refill()
            if (not isinstance(ref.get("id"), str) or set(ref) - {"id", "target", "job_id"}
                    or any(not isinstance(value, str) for value in ref.values()) or end - pos > _CHUNK):
                raise ValueError("invalid legacy job reference")
            if visit is not None:
                visit(ref)
            count += 1
            pos = end
            if peek() == "]":
                break
            if buf[pos] != ",":
                raise ValueError("expected a separator")
            pos += 1
    return count, buf[pos + 1:]


def _read_legacy(file, visit=None):
    # Older writers embedded this one unbounded list in an otherwise small object.
    # Prove the skipped array's location in the decoded envelope before accepting it.
    prefix = file.read(RECEIPT_LIMIT)
    match = _LEGACY_ARRAY.search(prefix)
    if not match:
        raise ValueError("missing legacy array")
    file.seek(match.end())
    with io.TextIOWrapper(file, encoding="utf-8") as stream:
        count, tail = _legacy_array(stream, visit)
        tail += stream.read(RECEIPT_LIMIT - match.start() + 1)
    marker = "legacy-array-" + os.urandom(16).hex()
    envelope = prefix[:match.end() - 1] + json.dumps(marker).encode() + tail.encode("utf-8")
    if len(envelope) > RECEIPT_LIMIT:
        raise ValueError("oversized envelope")
    record = json.loads(envelope)
    backup = record.get("backup") if isinstance(record, dict) else None
    if not isinstance(backup, dict) or backup.get("job_references") != marker:
        raise ValueError("unexpected array location")
    del backup["job_references"]
    backup["job_reference_count"] = count
    return record


def read_receipt(path):
    try:
        with open_update_record(path) as file:
            if os.fstat(file.fileno()).st_size > RECEIPT_LIMIT:
                record = _read_legacy(file)
            else:
                raw = file.read(RECEIPT_LIMIT + 1)
                if len(raw) > RECEIPT_LIMIT:
                    raise ValueError("oversized receipt")
                record = json.loads(raw.decode("utf-8"))
        if not isinstance(record, dict) or path.name != f"update-{record.get('id')}.json":
            raise ValueError("unexpected update identity")
        return record
    except (ValueError, OSError, RecursionError):
        raise RemoteError("invalid_update_record", "The local update receipt could not be read safely") from None


def compact_legacy_receipts(directory):
    """Under the worker lock, keep the original evidence and make history readable after rollback."""
    for path in directory.glob("update-*.json"):
        dist._safe_path(path)
        if path.stat().st_size <= RECEIPT_LIMIT:
            continue
        record = read_receipt(path)
        archive = path.with_name("legacy-" + path.name)
        dist._safe_path(archive)
        # A crash before publication leaves the original receipt queryable. An
        # existing archive must agree before the original may be replaced.
        digest = dist._digest(path)
        if archive.exists():
            if digest != dist._digest(archive):
                raise RemoteError("invalid_update_record", "The retained legacy receipt differs from the current history")
        else:
            temporary = archive.with_name(f".legacy-{uuid.uuid4().hex}.tmp")
            try:
                with temporary.open("xb") as out, path.open("rb") as old:
                    temporary.chmod(0o600)
                    shutil.copyfileobj(old, out, _CHUNK)
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(temporary, archive)
            finally:
                temporary.unlink(missing_ok=True)
        record["backup"].update(legacy_receipt=archive.name, legacy_sha256=digest)
        write_receipt(path, record)


def database_snapshot(home, directory):
    source = home / "state.sqlite3"
    dist._safe_path(source)
    if not source.exists():
        return {"database": None, "job_reference_count": 0, "sha256": None}
    backup = directory / "state-before.sqlite3"
    dist._safe_path(backup)
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as origin:
        with closing(sqlite3.connect(backup)) as target:
            origin.backup(target)
            count = target.execute("SELECT count(*) FROM records WHERE kind='job_reference'").fetchone()[0]
    backup.chmod(0o600)
    return {"database": str(backup), "job_reference_count": count, "sha256": dist._digest(backup)}


def verify_references(home, directory, snapshot, *, legacy=False):
    if snapshot.get("database") is None and snapshot.get("job_reference_count") == 0 and snapshot.get("sha256") is None:
        return
    backup, live = directory / "state-before.sqlite3", home / "state.sqlite3"
    dist._safe_path(backup)
    dist._safe_path(live)
    try:
        if snapshot.get("database") != str(backup) or (not legacy and dist._digest(backup) != snapshot.get("sha256")):
            raise ValueError("unexpected backup")
        with closing(sqlite3.connect(live.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("ATTACH DATABASE ? AS prior", (backup.as_uri() + "?mode=ro",))
            count = db.execute("SELECT count(*) FROM prior.records WHERE kind='job_reference'").fetchone()[0]
            changed = db.execute("""
                SELECT 1 FROM prior.records AS old
                LEFT JOIN main.records AS live ON live.id=old.id AND live.kind='job_reference'
                WHERE old.kind='job_reference' AND (
                    live.id IS NULL OR json_extract(live.data,'$.id') IS NOT json_extract(old.data,'$.id')
                    OR (json_type(old.data,'$.target') IS NOT NULL
                        AND json_extract(live.data,'$.target') IS NOT json_extract(old.data,'$.target'))
                    OR (json_type(old.data,'$.job_id') IS NOT NULL
                        AND json_extract(live.data,'$.job_id') IS NOT json_extract(old.data,'$.job_id'))
                ) LIMIT 1""").fetchone()
            if count != snapshot.get("job_reference_count") or changed:
                raise ValueError("job identities changed")
    except (OSError, ValueError, sqlite3.Error):
        raise RemoteError("update_verification_failed",
                          "The retained database snapshot or original durable job identities could not be verified") from None


def verify_original_receipt(home, receipt):
    """Recovery must also preserve the identities from before the original failed switch."""
    original = read_receipt(receipt)
    backup = original.get("backup")
    if backup is None:  # Preparation ended before quiescing or taking a snapshot.
        return
    work = receipt.parent / f"work-{original['id']}"
    if "sha256" in backup:
        verify_references(home, work, backup)
        return
    # Workers through 0.14.0 also recorded each identity as independent evidence.
    refs = backup.get("job_references")
    count = len(refs) if isinstance(refs, list) else backup.get("job_reference_count")
    verify_references(home, work, dict(backup, job_reference_count=count), legacy=True)
    if not count:
        return
    try:
        with closing(sqlite3.connect((home / "state.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
            def verify(ref):
                row = db.execute("SELECT data FROM records WHERE kind='job_reference' AND id=?", (ref["id"],)).fetchone()
                current = json.loads(row[0]) if row else {}
                if any(current.get(key) != value for key, value in ref.items()):
                    raise ValueError("original identity changed")

            if refs is not None:
                for ref in refs:
                    verify(ref)
            else:
                archive = receipt.with_name("legacy-" + receipt.name)
                dist._safe_path(archive)
                if backup.get("legacy_receipt") != archive.name or backup.get("legacy_sha256") != dist._digest(archive):
                    raise ValueError("unexpected legacy evidence")
                with archive.open("rb") as file:
                    summary = _read_legacy(file, verify)
                if summary["id"] != original["id"] or summary["backup"]["job_reference_count"] != count:
                    raise ValueError("legacy receipt changed")
    except (KeyError, TypeError, ValueError, OSError, sqlite3.Error, RecursionError):
        raise RemoteError("update_verification_failed", "The original update receipt's job identities could not be verified") from None


def can_recover(record, pending_id=None):
    if (record.get("state") not in RECOVERY_STATES
            or record.get("recovery", {}).get("state") == "restored"
            or (pending_id and pending_id not in {record.get("id"), record.get("recovery_of")})):
        return False
    original = record.get("plan", {}).get("current_version")
    if not isinstance(original, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", original):
        return False
    phases = {"quiescing", "activating", "verifying", "recovering"}
    return (record.get("recovery", {}).get("state") == "needs_attention"
            or record.get("id") == pending_id or record.get("last_state") in phases
            or any(event.get("state") in phases for event in record.get("events", []) if isinstance(event, dict)))

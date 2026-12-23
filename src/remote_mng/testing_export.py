"""One bounded evidence snapshot for the console, CLI and full MCP toolbox."""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import zipfile

from .errors import RemoteError
from .file_transfer import local_transfer_path
from .redact import public_record

_PAGE = 262144
_MAX_STREAM = 2 * 1024**3


def _check_size(size):
    if type(size) is not int or not 0 <= size <= _MAX_STREAM:
        raise RemoteError("export_too_large", "An evidence stream exceeds the 2 GiB export limit")


async def _write_stream(call, archive, record, stream, segments):
    """Pin the report's byte boundary even if the run produces more logs while paging."""
    params = {"id": record["id"], "stream": stream, "offset": 0, "limit": _PAGE}
    page = await call("test.logs", params)
    end = record.get("log_sizes", {}).get(stream)
    if end is None:
        # A queued run has no log_sizes yet. Never extend that empty snapshot
        # with output written between the report and our first page request.
        end = (sum(item["size"] for item in segments if item["name"].startswith(stream + "."))
               if segments is not None else page.get("size", page.get("next_offset", 0)))
    _check_size(end)
    incomplete = bool(record.get("log_incomplete"))
    position = 0
    name = "raw.bin" if stream == "raw" else "normalized.log"
    with archive.open(name, "w", force_zip64=end >= zipfile.ZIP64_LIMIT) as output:
        while True:
            if stream == "raw":
                try:
                    payload = base64.b64decode(page.get("data_base64"), validate=True)
                except (ValueError, TypeError):
                    raise RemoteError("raw_unavailable", "Original evidence could not be decoded") from None
            else:
                payload = page.get("data", "").encode("utf-8")
            if (page.get("offset", position) != position or page.get("gap")
                    or page.get("next_offset") != position + len(payload) or (not payload and position < end)):
                raise RemoteError("test_archive_gap", "The evidence snapshot has a missing byte range", {"gap": True})
            incomplete |= bool(page.get("log_incomplete"))
            output.write(payload[:end - position])
            position += len(payload)
            if position >= end:
                break
            page = await call("test.logs", {**params, "offset": position, "limit": min(_PAGE, end - position)})
    return {"snapshot_end": end, "log_incomplete": incomplete}


def _write_local_raw(archive, home, record, segments):
    """Only a developer at the local terminal can request this copy. No raw RPC exists."""
    directory = home.resolve() / "testing" / "runs" / record["id"]
    parts = [item for item in segments if item["name"].startswith("raw.")]
    end = sum(item["size"] for item in parts)
    _check_size(end)
    if not end or end != record.get("log_sizes", {}).get("raw") or directory.resolve() != directory:
        raise RemoteError("raw_unavailable", "Original evidence is missing or incomplete")
    with archive.open("raw.bin", "w", force_zip64=end >= zipfile.ZIP64_LIMIT) as target:
        for index, part in enumerate(parts):
            path = directory / f"raw.{index:08d}.bin"
            if path.name != part["name"] or path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
                raise RemoteError("test_archive_gap", "A raw evidence segment is missing or linked")
            digest = hashlib.sha256()
            remaining = part["size"]
            with path.open("rb") as source:
                while remaining and (chunk := source.read(min(_PAGE, remaining))):
                    target.write(chunk)
                    digest.update(chunk)
                    remaining -= len(chunk)
            if remaining or digest.hexdigest() != part["sha256"]:
                raise RemoteError("test_archive_gap", "Raw evidence changed during export")
    return {"snapshot_end": end, "log_incomplete": bool(record.get("log_incomplete"))}


async def write_evidence(call, run_id, bundle, *, include_raw=False, local_home=None):
    result = await call("test.report", {"id": run_id, "format": "json"})
    report = result["report"]
    record = report["run"]
    if "state" not in record:
        record = await call("test.get", {"id": run_id})
    if record.get("id") != run_id:
        raise RemoteError("invalid_test_report", "The report does not belong to the requested test")
    streams = {}
    manifest = {"task_id": run_id, "created_at": time.time(), "snapshot": True,
                "state": record.get("state"), "includes_raw": include_raw, "streams": streams,
                "raw_capture": public_record(record.get("raw_capture")),
                "notice": "A running test may produce more evidence after this snapshot. "
                          "Evidence may contain device-specific confidential information."}
    with zipfile.ZipFile(bundle, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("result.json", json.dumps(public_record(result), ensure_ascii=False, indent=2))
        archive.writestr("task.json", json.dumps(public_record(record), ensure_ascii=False, indent=2))
        with archive.open("events.jsonl", "w") as output:
            for event in report.get("events", record.get("events", [])):
                output.write((json.dumps(public_record(event), ensure_ascii=False) + "\n").encode())
        streams["normalized"] = await _write_stream(call, archive, record, "normalized", report.get("archive"))
        if include_raw:
            if local_home is None:
                streams["raw"] = await _write_stream(call, archive, record, "raw", report.get("archive"))
            else:
                streams["raw"] = _write_local_raw(archive, local_home, record, report["archive"])
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    return manifest, record.get("verdict")


def _confirm_raw(client, run_id, destination, as_json):
    if (as_json or (client.caller or {}).get("kind") != "cli" or not re.fullmatch("[a-f0-9]{32}", run_id)
            or not all(stream and stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr))):
        raise RemoteError("raw_confirmation_required", "Original bytes require a developer's interactive local terminal")
    print(f"原始证据可能包含密码和设备私密信息。仅在受保护的本机目录保存。\n"
          f"任务 {run_id}\n导出到 {str(destination)!r}\n输入完整任务 ID 确认，直接回车取消。", file=sys.stderr)
    if sys.stdin.readline().strip() != run_id:
        raise RemoteError("raw_confirmation_required", "Original byte export was not confirmed")


async def export_evidence(client, run_id, output, *, include_raw=False, as_json=True):
    """Publish a private, complete new ZIP or leave the destination untouched."""
    destination = local_transfer_path(Path(output).expanduser().absolute())
    if include_raw:
        _confirm_raw(client, run_id, destination, as_json)
    try:
        if os.path.lexists(destination):
            raise FileExistsError
        fd, filename = tempfile.mkstemp(dir=destination.parent)
        temp = Path(filename)
        try:
            with os.fdopen(fd, "w+b") as bundle:
                manifest, verdict = await write_evidence(client.call, run_id, bundle, include_raw=include_raw,
                                                         local_home=client.home if include_raw else None)
                size = bundle.tell()
                bundle.seek(0)
                sha256 = hashlib.file_digest(bundle, "sha256").hexdigest()
            os.link(temp, destination)
        finally:
            temp.unlink(missing_ok=True)
    except FileExistsError:
        raise RemoteError("destination_exists", "Choose a new output file. No evidence was overwritten") from None
    except OSError:
        raise RemoteError("export_failed", "Check evidence availability and choose a writable local directory") from None
    return {"id": run_id, "state": manifest["state"], "verdict": verdict,
            "log_incomplete": any(item["log_incomplete"] for item in manifest["streams"].values()),
            "export": {"path": str(destination), "bytes": size, "sha256": sha256,
                       "includes_raw": include_raw, "streams": manifest["streams"]}}

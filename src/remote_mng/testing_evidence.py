"""Bounded terminal normalization, deterministic test evidence and segmented archives."""
from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path
import re
import shutil

from .errors import RemoteError
from .testing_models import compile_pattern


class Normalizer:
    """Incremental line projection. Control strings never become business evidence."""

    def __init__(self):
        self.line = []
        self.column = 0
        self.state = "text"
        self.sequence = ""

    def _csi(self, end):
        params = self.sequence.lstrip("?").split(";")
        amount = min(65536, int(params[0])) if params and params[0].isdigit() else 1
        if end in {"G", "`"}:
            self.column = max(0, amount - 1)
        elif end == "C":
            self.column = min(65536, self.column + max(1, amount))
        elif end == "D":
            self.column = max(0, self.column - max(1, amount))
        elif end == "K":
            mode = int(params[0]) if params and params[0].isdigit() else 0
            if mode == 0:
                del self.line[self.column:]
            elif mode == 1:
                self.line[:min(len(self.line), self.column + 1)] = [" "] * min(len(self.line), self.column + 1)
            elif mode == 2:
                self.line = []
        self.sequence = ""

    def feed(self, text):
        lines = []
        for char in text:
            if self.state == "string":
                if char in {"\x07", "\x9c"}:
                    self.state = "text"
                elif char == "\x1b":
                    self.state = "string_escape"
                continue
            if self.state == "string_escape":
                self.state = "text" if char == "\\" else "string"
                continue
            if self.state == "escape":
                if char == "[":
                    self.state = "csi"
                elif char in "]PX^_":
                    self.state = "string"
                elif char in "()*+-./":
                    self.state = "charset"
                else:
                    self.state = "text"
                continue
            if self.state == "charset":
                self.state = "text"
                continue
            if self.state == "csi":
                if "@" <= char <= "~":
                    self._csi(char)
                    self.state = "text"
                elif len(self.sequence) < 256:
                    self.sequence += char
                continue
            if char == "\x1b":
                self.state = "escape"
            elif char == "\x9b":
                self.state = "csi"
            elif char in {"\x90", "\x98", "\x9d", "\x9e", "\x9f"}:
                self.state = "string"
            elif char == "\r":
                self.column = 0
            elif char == "\b":
                self.column = max(0, self.column - 1)
            elif char == "\t":
                self.column = (self.column // 8 + 1) * 8
            elif char == "\n":
                lines.append("".join(self.line) + "\n")
                self.line = []
                self.column = 0
            elif ord(char) >= 32 and not 0x7F <= ord(char) < 0xA0:
                if self.column >= 65536 or len(self.line) >= 65536:
                    raise RemoteError("test_line_limit", "A terminal line exceeds the bounded parser capacity")
                if self.column >= len(self.line):
                    self.line.extend(" " * (self.column - len(self.line)))
                    self.line.append(char)
                else:
                    self.line[self.column] = char
                self.column += 1
        return lines

    def tail(self):
        return "".join(self.line)


class ResultParser:
    def __init__(self, definition, run_id):
        self.definition = definition
        self.run_id = run_id
        self.started = False
        self.remote_id = None
        self.result = None
        self.metrics = {}
        self.evidence = []
        self.cancel_requested = False

    def _match(self, pattern, line):
        values = {"run_id": self.run_id}
        if self.remote_id is not None:
            values["remote_id"] = self.remote_id
        elif "{remote_id}" in pattern:
            return None
        try:
            return compile_pattern(pattern, values).fullmatch(line, timeout=0.02)
        except TimeoutError:
            raise RemoteError("test_parser_timeout", "A test rule exceeded its bounded matching time") from None

    def line(self, line, start, end):
        text = line.rstrip("\n")
        proof = {"stream": "normalized", "start": start, "end": end,
                 "sha256": hashlib.sha256(line.encode()).hexdigest(), "parser_version": self.definition["parser_version"]}
        if not self.started:
            match = self._match(self.definition["start_pattern"], text)
            if match:
                self.started = True
                self.remote_id = match.groupdict().get("remote_id")
                self.evidence.append({**proof, "event": "started"})
                return "started"
            return None
        if self.result is not None:
            return None
        events = []
        success = self._match(self.definition["success_pattern"], text)
        failure = self._match(self.definition["failure_pattern"], text)
        if success:
            events.append("pass")
        if failure:
            events.append("fail")
        if self.cancel_requested and self.definition.get("cancel_pattern") and self._match(self.definition["cancel_pattern"], text):
            events.append("cancelled")
        if len(events) > 1:
            raise RemoteError("test_ambiguous_result", "The same output matches conflicting result rules")
        if events:
            self.result = events[0]
            self.evidence.append({**proof, "event": self.result})
            match = success or failure
            if match:
                for name, value in match.groupdict().items():
                    if name in {"run_id", "remote_id"} or value is None:
                        continue
                    try:
                        if re.fullmatch(r"[-+]?\d+", value):
                            value = int(value)
                        elif re.fullmatch(r"[-+]?(?:\d+\.\d*|\d*\.\d+)(?:[eE][-+]?\d+)?", value):
                            import math
                            value = float(value)
                            if not math.isfinite(value):
                                raise ValueError()
                    except (ValueError, OverflowError):
                        raise RemoteError("test_invalid_metric", "A result metric cannot be represented as a finite JSON value") from None
                    self.metrics[name] = {"value": value, "evidence": proof}
            return self.result
        for name, rule in self.definition.get("metrics", {}).items():
            match = self._match(rule["pattern"], text)
            if match:
                value = match.group("value")
                try:
                    value = {"string": str, "integer": int, "number": float}[rule.get("type", "string")](value)
                    if isinstance(value, float):
                        import math
                        if not math.isfinite(value):
                            raise ValueError()
                except (ValueError, OverflowError):
                    raise RemoteError("test_invalid_metric", "A test metric does not match its configured type") from None
                self.metrics[name] = {"value": value, "evidence": proof}
        return None


class Archive:
    """Per-run segments never rotate away evidence; exceeding quota is explicit failure."""

    SEGMENT = 1024 * 1024

    def __init__(self, root: Path, run_id: str, maximum: int, min_free: int):
        if not re.fullmatch(r"[a-f0-9]{32}", run_id):
            raise RemoteError("invalid_test_id", "Invalid test ID")
        self.path = root / run_id
        self.path.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.maximum = maximum
        self.min_free = min_free

    def segments(self, stream):
        if stream not in {"raw", "normalized", "events"}:
            raise RemoteError("invalid_stream", "Test stream must be normalized, raw or events")
        return sorted(self.path.glob(stream + ".*.bin"))

    def size(self, stream):
        return sum(item.stat().st_size for item in self.segments(stream))

    def append(self, stream, payload):
        if not payload:
            return self.size(stream)
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        total = sum(item.stat().st_size for item in self.path.glob("*.bin"))
        if total + len(payload) > self.maximum:
            raise RemoteError("test_archive_quota", "Test archive quota reached; evidence is incomplete and the resource remains held")
        if shutil.disk_usage(self.path).free - len(payload) < self.min_free:
            raise RemoteError("test_archive_space", "Not enough free space to safely archive test evidence")
        paths = self.segments(stream)
        index = int(paths[-1].stem.split(".")[-1]) if paths else 0
        path = paths[-1] if paths else self.path / f"{stream}.{index:08d}.bin"
        try:
            cursor = 0
            while cursor < len(payload):
                occupied = path.stat().st_size if path.exists() else 0
                if occupied >= self.SEGMENT:
                    index += 1
                    path = self.path / f"{stream}.{index:08d}.bin"
                    occupied = 0
                amount = min(len(payload) - cursor, self.SEGMENT - occupied)
                with path.open("ab") as out:
                    if os.name != "nt":
                        os.chmod(path, 0o600)
                    out.write(payload[cursor:cursor + amount])
                    out.flush()
                cursor += amount
            return self.size(stream)
        except OSError:
            raise RemoteError("test_archive_write", "Test evidence could not be written; remote state remains unconfirmed") from None

    def read(self, stream, offset, limit, expected_size=None):
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 262144:
            raise RemoteError("invalid_range", "offset must be nonnegative; limit must be 1..262144")
        segments = self.segments(stream)
        if any(int(path.stem.split(".")[-1]) != index for index, path in enumerate(segments)):
            raise RemoteError("test_archive_gap", "An archive segment is missing; offsets must not be collapsed", {"gap": True})
        if any(path.stat().st_size != self.SEGMENT for path in segments[:-1]):
            raise RemoteError("test_archive_gap", "An archive segment has been truncated", {"gap": True})
        size = self.size(stream)
        if expected_size is not None and size != expected_size:
            raise RemoteError("test_archive_gap", "Saved archive size differs from the recorded evidence range", {"gap": True})
        if offset > size:
            raise RemoteError("invalid_offset", "Offset is beyond the saved test stream", {"size": size})
        chunks = []
        skip = offset
        need = limit + (4 if stream != "raw" else 0)
        for path in self.segments(stream):
            length = path.stat().st_size
            if skip >= length:
                skip -= length
                continue
            with path.open("rb") as src:
                src.seek(skip)
                chunk = src.read(need)
            chunks.append(chunk)
            need -= len(chunk)
            skip = 0
            if need <= 0:
                break
        payload = b"".join(chunks)
        if stream != "raw":
            # Saved cursors are codepoint aligned. Reject an invented cursor inside one.
            if payload and 0x80 <= payload[0] <= 0xBF:
                raise RemoteError("invalid_offset", "Text offset must be a UTF-8 character boundary")
            cut = min(limit, len(payload))
            while cut < len(payload) and 0x80 <= payload[cut] <= 0xBF:
                cut += 1
            payload = payload[:cut]
        else:
            payload = payload[:limit]
        return {"stream": stream, "offset": offset, "next_offset": offset + len(payload), "size": size,
                "eof": offset + len(payload) >= size, "has_more": offset + len(payload) < size, "gap": False,
                "data": "" if stream == "raw" else payload.decode("utf-8"),
                "data_base64": base64.b64encode(payload).decode(),
                "encoding": "base64" if stream == "raw" else "utf-8"}

    def manifest(self):
        result = []
        for item in sorted(self.path.glob("*.bin")):
            with item.open("rb") as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
            result.append({"name": item.name, "size": item.stat().st_size, "sha256": digest})
        return result


def replay(definition, text, run_id="replay"):
    if not isinstance(text, str) or len(text.encode("utf-8")) > 2 * 1024 * 1024:
        raise RemoteError("invalid_replay", "Replay accepts at most 2 MiB of text")
    normalizer, parser = Normalizer(), ResultParser(definition, run_id)
    cursor = 0
    normalized = []
    for line in normalizer.feed(text):
        end = cursor + len(line.encode())
        parser.line(line, cursor, end)
        normalized.append(line)
        cursor = end
    return {"run_id": run_id, "started": parser.started, "verdict": parser.result or "unknown",
            "remote_id": parser.remote_id, "evidence": parser.evidence, "metrics": parser.metrics,
            "normalized": "".join(normalized), "pending_line": normalizer.tail(),
            "notice": "Replay only; no device command was sent. This does not certify a real device."}

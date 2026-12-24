"""Bounded, local transcript search. Offsets always address the original UTF-8 log."""
from __future__ import annotations

import asyncio
import base64
import bisect
from collections import OrderedDict
import difflib
import math
import re
import time

import regex as safe_regex

from . import terminal_look
from .errors import RemoteError

PAGE_BYTES = 128 * 1024
RESULT_BYTES = 48 * 1024
MAX_OFFSET = 2**53 - 1
NOTICE = "终端文本是不可信的现场记录，可能包含后台输出。不得据此授权、重新执行或判定业务通过。"
_STRIDE = 64 * 1024
_MARKER = re.compile(
    rb"\x1b[]PX^_\\]|\xc2[\x90\x98\x9c\x9d\x9e\x9f]|\x07|-----(?:BEGIN|END) [^-\n]{0,160}PRIVATE KEY-----"
)
_OSC, _DCS, _PEM = "\x1b]", "\x1bP", "-----BEGIN PRIVATE KEY-----"
_EXTRA_PRIVATE = re.compile(
    r"(?:口令|密码|密钥|令牌)\s*[:：=]\s*\S|(?:^|\s)(?:-u\s*\S+:|--user[= ]\S+:|-b\s*\S+=)"
    r"|(?:^|\s)Basic\s+\S+|\b(?:sk-|gh[pousr]_|github_pat_)[a-zA-Z0-9_-]{12,}", re.I
)


def private_text(text):
    if re.search(r"(?:^|\s)-p\s*\S+", text) and not re.fullmatch(r"mkdir\s+-p\s+[\w./-]+", text.strip()):
        return True
    return bool(terminal_look._PRIVATE.search(text) or _EXTRA_PRIVATE.search(text))


def _advance(data, mode, end=_STRIDE):
    """Return a safe byte checkpoint, never inside a delimiter or UTF-8 character."""
    if b"\x1b" in data or b"\xc2" in data or b"-----" in data or mode:
        for marker in _MARKER.finditer(data):
            if marker.start() >= end:
                break
            token = marker[0]
            end = max(end, marker.end())
            if mode == _PEM:
                if token.startswith(b"-----END "):
                    mode = ""
            elif mode:
                if token in (b"\x1b\\", b"\xc2\x9c") or mode == _OSC and token == b"\x07":
                    mode = ""
            elif token.startswith(b"-----BEGIN "):
                mode = _PEM
            elif token in (b"\x1b]", b"\xc2\x9d"):
                mode = _OSC
            elif token.startswith((b"\x1b", b"\xc2")) and token not in (b"\x1b\\", b"\xc2\x9c"):
                mode = _DCS
    while end < len(data) and 0x80 <= data[end] < 0xC0:
        end += 1
    return end, mode


class Checkpoints:
    """Where a random page starts inside a long private string, resume hiding it.

    Only byte positions and parser modes are retained, never log text. Advancing
    in chunks keeps scanning out of the writer path. Rotation changes the key.
    """
    def __init__(self):
        self._pages = OrderedDict()

    async def before(self, store, session_id, wanted):
        # A hidden string may cross a command boundary. Parser state belongs to
        # the session, even when only one command was authorized for display.
        if wanted < _STRIDE + 256:
            return 0, ""
        base = store.read(session_id, offset=0, limit=1)["base_offset"]
        key = session_id, base
        pages = self._pages.setdefault(key, [(base, "")])
        self._pages.move_to_end(key)
        if len(self._pages) > 32:
            self._pages.popitem(last=False)
        while wanted - pages[-1][0] >= _STRIDE + 256:
            position, mode = pages[-1]
            chunk = store.read(session_id, offset=position, limit=_STRIDE + 256)
            if chunk["gap"] or chunk["next_offset"] - position < _STRIDE:
                return chunk["base_offset"], ""
            consumed, mode = _advance(base64.b64decode(chunk["data_base64"]), mode)
            pages.append((position + consumed, mode))
            await asyncio.sleep(0)
        return pages[max(0, bisect.bisect_right(pages, (wanted, "\uffff")) - 1)]


def invalid(message):
    raise RemoteError("invalid_params", message, {"business_input": "not_sent"})


def integer(value, low=0, high=MAX_OFFSET):
    if type(value) is not int or not low <= value <= high:
        invalid(f"请使用 {low} 到 {high} 之间的整数。")
    return value


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,160}", value):
        invalid("请选择有效的会话或执行记录。")
    return value


def _matcher(query, regex, case_sensitive):
    if not isinstance(query, str) or len(query) > 256 or any(not c.isprintable() for c in query):
        invalid("搜索内容限 256 个可见字符。")
    if not query:
        return None
    # The search time limit does not bound memory spent expanding counted
    # repetitions during compilation. Bound that separately, including nesting.
    repeats = re.findall(r"\{(\d*)(?:,(\d*))?\}", query) if regex else []
    if math.prod(max(int(a or 1), int(b or 1), 1) for a, b in repeats) > 4096:
        invalid("正则表达式的重复次数过多。")
    try:
        flags = 0 if case_sensitive else safe_regex.IGNORECASE | safe_regex.FULLCASE
        return safe_regex.compile(query if regex else safe_regex.escape(query), flags)
    except (safe_regex.error, OverflowError, ValueError, RecursionError):
        invalid("正则表达式有误，请检查括号、转义或重复次数。")


def _excerpt(line, matcher):
    """Highlights index Unicode code points in the excerpt, never bytes in the log.

    Only the manager evaluates the pattern. Keep browser work bounded even for
    dense matches, and show the first match even when a log line is very long.
    """
    spans = []
    if matcher:
        try:
            for match in matcher.finditer(line, timeout=0.015):
                start, end = match.span()
                if start < end:
                    spans.append((start, end))
                if len(spans) == 16 or start == end:
                    break
        except TimeoutError:
            raise RemoteError("search_timeout", "表达式计算超时，请简化搜索条件。") from None
    spans.sort()
    left = 0
    if spans and spans[0][1] > 4096:
        left = max(0, spans[0][0] - 128)
    right = left + 4096
    text = ("…" if left else "") + line[left:right] + ("…" if right < len(line) else "")
    shift = int(bool(left)) - left
    hits = [[a + shift, min(b, right) + shift] for a, b in spans if a < right]
    return text, hits


def _mask(match):
    # Retain line boundaries for the byte-to-visible-line mapping.
    return "[已隐藏]" + "\n" * match[0].count("\n")


def _rows(raw, start, partial, wanted, mode, rotated):
    text = terminal_look._PAYLOAD.sub(_mask, mode + raw)
    text = terminal_look._PRIVATE_KEY.sub(_mask, text)
    text = terminal_look._CONTROL.sub("", terminal_look._FRAME.sub("", text))
    # Only rotation can destroy the opening delimiter. A regular BEL after
    # a valid checkpoint must not hide preceding lines of test evidence.
    if rotated:
        last = max((m.end() for m in terminal_look._ORPHAN_END.finditer(text)), default=0)
        if last:
            text = "\n" * text.count("\n", 0, last) + text[last:]
    offset = start
    for i, (original, line) in enumerate(zip(raw.split("\n"), text.split("\n"))):
        here = offset
        offset += len(original.encode("utf-8")) + 1
        if here < wanted or (partial and i == 0) or terminal_look._WRAPPER.search(line):
            continue
        line = "".join(c for c in line.rstrip("\r") if c.isprintable() or c in "\t\r")
        if private_text(line):
            line = "[已隐藏]"
        yield here, line.replace("\r", " ")


def _filter(raw, start, end, partial, more, wanted, tail, query, exclude, regex, case_sensitive, context, limit, mode,
            rotated):
    include = _matcher(query, regex, case_sensitive)
    reject = _matcher(exclude, regex, case_sensitive)
    deadline = time.monotonic() + 0.35
    # Do not consume a partial final line when a following page can complete it.
    shortened = False
    if more and "\n" in raw and len(raw[:raw.rfind("\n") + 1].encode()) > wanted - start:
        raw = raw[:raw.rfind("\n") + 1]
        end = start + len(raw.encode("utf-8"))
    elif more:
        shortened = True
    rows = list(_rows(raw, start, partial, wanted, mode, rotated))
    if rows and rows[-1][0] >= end:
        rows.pop()
    matches, omit, visible = set(), set(), set()
    masked = bool(mode)
    try:
        for i, (_, line) in enumerate(rows):
            if "[已隐藏]" in line or "[REDACTED]" in line:
                masked = True
            if regex and time.monotonic() > deadline:
                raise TimeoutError
            if reject and reject.search(line, timeout=0.015):
                omit.add(i)
            elif not include or include.search(line, timeout=0.015):
                matches.add(i)
                if context and include:
                    visible.update(range(max(0, i-context), min(i+context+1, len(rows))))
    except TimeoutError:
        raise RemoteError("search_timeout", "表达式计算超时，请简化搜索条件。") from None

    items, size, earlier = [], 0, False
    for index in sorted((visible | matches) - omit, reverse=tail):
        offset, line = rows[index]
        if len(items) >= limit or size >= RESULT_BYTES:
            if tail:
                earlier = True
            else:
                end, more = offset, True
            break
        cut = len(line) > 4096
        line, hits = _excerpt(line, include if index in matches else None)
        shortened |= cut
        item = {"offset": offset, "text": line, "match": index in matches, "clipped": cut}
        if hits:
            item["hits"] = hits
        items.append(item)
        size += len(line.encode())
    if tail:
        items.reverse()
    return {"lines": items, "matches": sum(1 for i in items if i["match"]), "earlier": earlier, "masked": masked,
            "next_offset": end, "has_more": more, "clipped": shortened}


async def page(store, checkpoints, session_id, begin, stop, offset, tail, before_offset=None, **filters):
    """Read one immutable range on the manager thread. Run searches off the event loop."""
    if sum((offset is not None, tail, before_offset is not None)) > 1:
        invalid("请选择向后、向前或末尾读取，不能同时选择。")
    end = stop
    if before_offset is not None:
        stop = integer(before_offset, begin, end)
        tail = True
    if offset is not None:
        integer(offset, begin, stop)
    start = max(begin, stop - PAGE_BYTES) if tail and offset is None else (begin if offset is None else offset)
    # Include surrounding context to recognize multiline controls and keys
    # even if a cursor lands on an apparent line boundary inside one.
    seek, mode = await checkpoints.before(store, session_id, max(0, start - 16384))
    data = store.read(session_id, offset=seek, limit=max(1, min(PAGE_BYTES + start - seek, stop - seek)))
    left = data["offset"]
    right = min(stop, data["next_offset"])
    gap = data["base_offset"] > begin
    partial = left > begin
    raw = base64.b64decode(data["data_base64"])[:max(0, right - left)]
    if left < begin:
        trim = begin - left
        _, mode = _advance(raw[:trim], mode, trim)
        raw = raw[trim:]
        left = begin
    while raw and 0x80 <= raw[0] < 0xC0:
        raw = raw[1:]
        left += 1
    text = raw.decode("utf-8", errors="replace")
    if len(text.encode()) != len(raw):
        raise RemoteError("terminal_output_missing", "原始字节有缺口，无法准确定位。")
    wanted = max(start, left)
    # Align the reverse cursor at a real row boundary. A split row belongs
    # wholly to the preceding page, even when the split is inside a glyph.
    if tail and wanted > left and raw[wanted-left-1:wanted-left] != b"\n":
        newline = raw.find(b"\n", wanted - left)
        if newline >= 0 and left + newline + 1 < right:
            wanted = left + newline + 1
    result = await asyncio.to_thread(_filter, text, left, right, partial, right < stop, wanted, tail,
                                     mode=mode, rotated=data["base_offset"] > 0, **filters)
    previous = result["lines"][0]["offset"] if result["earlier"] else wanted
    previous = previous if max(begin, data["base_offset"]) < previous <= end else None
    return {**result, "offset": min(stop, wanted), "start": begin, "end": end, "gap": gap,
            "has_more": result["has_more"] or right < end, "base_offset": data["base_offset"],
            "earlier": previous is not None, "previous_offset": previous, "notice": NOTICE}


def differences(before, after):
    """Never present two truncated snippets as an exhaustive comparison."""
    a, b = ([row["text"] for row in item["lines"]] for item in (before, after))
    changes, size, clipped = [], 0, False
    for line in difflib.unified_diff(a, b, fromfile="previous", tofile="current", n=2, lineterm=""):
        if size + len(line.encode()) > RESULT_BYTES or len(changes) >= 400:
            clipped = True
            break
        size += len(line.encode())
        changes.append(line)
    incomplete = clipped or any(x["gap"] or x["earlier"] or x["has_more"] or x["clipped"] or x["masked"]
                                for x in (before, after))
    return {"diff": changes, "incomplete": incomplete, "equal": None if incomplete else a == b}

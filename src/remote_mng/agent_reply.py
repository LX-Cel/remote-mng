"""Strict Agent results and an ephemeral one-use, write-only return channel."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys

from .errors import RemoteError
from .runtime import command_prefix

LIMIT = 256 * 1024


def _bad():
    raise RemoteError("invalid_agent_result", "没有收到完整、唯一的 JSON 结果。请核对输出格式。")


def _pairs(pairs):
    if len(dict(pairs)) != len(pairs):
        _bad()
    return dict(pairs)


def decode(text):
    text = text.strip()
    if text.startswith("\x60\x60\x60") and text.endswith("\x60\x60\x60"):
        text = re.sub(r"^\x60{3}(?:json)?\s*", "", text[:-3], flags=re.I)
    try:
        value = json.loads(text, object_pairs_hook=_pairs, parse_constant=lambda _: _bad())
        if not isinstance(value, dict) or len(json.dumps(value, ensure_ascii=False).encode()) > LIMIT:
            _bad()
        return value
    except (ValueError, RecursionError):
        _bad()


def _read_file(path):
    if path.is_symlink() or not stat.S_ISREG(path.stat().st_mode):
        _bad()
    with path.open("rb") as stream:
        raw = stream.read(LIMIT + 1)
    if len(raw) > LIMIT:
        _bad()
    return raw.decode("utf-8-sig")


def channel_env(folder: Path, task_id: str):
    # The capability is scoped to one unpredictable private directory. There is no
    # general-purpose management token, RPC address or path in the model prompt.
    return {"RMG_AGENT_TASK_ID": task_id, "RMG_AGENT_REPLY_DIR": str(folder),
            "RMG_AGENT_SUBMIT_ARGV": json.dumps([*command_prefix(), "agent", "submit", "--task-id", task_id])}


def submit(task_id, filename):
    folder = Path(os.environ.get("RMG_AGENT_REPLY_DIR", ""))
    if (not re.fullmatch("[a-f0-9]{32}", task_id) or os.environ.get("RMG_AGENT_TASK_ID") != task_id
            or not folder.is_absolute() or not folder.is_dir() or folder.is_symlink()):
        raise RemoteError("agent_task_closed", "仅可在当前 Agent 任务中提交一次结果。")
    temp = folder / ("pending-" + secrets.token_hex(10))
    try:
        if filename == "-":
            raw = sys.stdin.buffer.read(LIMIT + 1)
            if len(raw) > LIMIT:
                _bad()
            text = raw.decode("utf-8-sig")
        else:
            text = _read_file(Path(filename))
        value = decode(text)
        if value.get("kind") not in ("draft", "analysis", "needs_input"):
            _bad()
        with temp.open("x", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False)
        # Hard link publishes the closed file without ever overwriting a previous submission.
        os.link(temp, folder / "result.json")
    except FileExistsError:
        raise RemoteError("agent_already_submitted", "本次任务已收到结果，请勿重复提交。") from None
    except (OSError, UnicodeError):
        raise RemoteError("agent_submit_failed", "请核对任务状态及 UTF-8 结果文件。") from None
    finally:
        temp.unlink(missing_ok=True)
    return {"submitted": True, "task_id": task_id, "awaiting_validation": True}


def submitted(folder):
    path = folder / "result.json"
    if path.is_file():
        try:
            return decode(_read_file(path))
        except (OSError, UnicodeError):
            _bad()


def claude_message(config, cwd, session, prompt):
    """Read only this invocation's UUID and cwd. Never discover, resume or scan other chats."""
    project = re.sub(r"[^a-zA-Z0-9]", "-", str(cwd))
    transcript = Path(config) / "projects" / project / f"{session}.jsonl"
    try:
        if not transcript.is_file() or transcript.is_symlink() or transcript.parent.is_symlink():
            return
        with transcript.open("rb") as stream:
            if os.fstat(stream.fileno()).st_size > 2 * 1024 * 1024:
                return
            prompted = False
            for line in stream:
                if not line.endswith(b"\n"):
                    return
                event = json.loads(line)
                if event.get("sessionId") != session or event.get("cwd") != str(cwd) or event.get("isSidechain"):
                    continue
                message = event.get("message", {})
                if event.get("type") == "user":
                    content = message.get("content")
                    if isinstance(content, list):
                        content = "".join(part.get("text", "") for part in content if part.get("type") == "text")
                    prompted = content == prompt
                    continue
                if not prompted or event.get("type") != "assistant":
                    continue
                if message.get("stop_reason") != "end_turn":
                    continue
                answer = "".join(part["text"] for part in message.get("content", []) if part.get("type") == "text")
                if answer:
                    return answer
    except (OSError, ValueError, AttributeError, KeyError, TypeError, RecursionError):
        return  # Unsupported layouts can still be handled via explicit selection in the UI.


def batch_value(text, intent, output, provider):
    text = text.strip()
    if (intent in ("terminal", "failure") and output != "json" and text
            and not text.startswith(("{", "[", "\x60\x60\x60"))):
        return {"kind": "analysis", "text": text}
    value = decode(text)
    # Some CLIs print the document itself. Treat it as an untrusted proposal
    # and still pass it through the same intent, schema and dependency checks.
    if value.get("format") == "remote-mng.workflow" and intent in ("create", "edit", "reuse"):
        return {"kind": "draft", "definition": value}
    return value

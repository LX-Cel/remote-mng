"""Passive evidence for console input and handback. Never probe the remote PTY."""
from __future__ import annotations

import re

from .errors import RemoteError
from .transports import terminal_prompt


_CONTROL_START = re.compile(r"[\x1b\x9b]")
_ALTERNATE_MODES = {47, 1047, 1049}
_MODE_PREFIXES = {0, 1, 4, 10, 104, *_ALTERNATE_MODES}
_PASTE = re.compile(r"\x1b\[(20[01])~")
# Do not mistake a percentage, arbitrary text ending with '$', or a continuation
# prompt for a clean shell. A verified framed Shell needs no prompt convention.
_PLAIN_PROMPT = re.compile(
    r"(?:^|[\r\n])(?:[\w.-]+@[\w.-]+(?::[^\r\n]{0,150})?|\[[^\r\n\]]{1,150}\]|[~/][^\r\n]{0,150})?"
    r"[ \t]*[#$][ \t]*\Z"
)
# BusyBox ash can request the cursor position (DSR 6) immediately after PS1.
# It is not prompt text. Keep all other unclassified terminal operations visible.
_DECORATION = re.compile(r"\x1b\[[0-9;]*m|\x1b\[\?2004[hl]|\x1b\[6n|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


def _incomplete_escape(data, sequences):
    """Keep only known partial control codes across transport/batch boundaries."""
    pos = data.rfind("\x1b", -8)
    if pos >= 0:
        suffix = data[pos:]
        if any(code.startswith(suffix) and code != suffix for code in sequences):
            return suffix
    return ""


def manual_input(data):
    """Reject terminal-generated focus, mouse and query replies on an idle lease."""
    if data in {"\x7f", "\b"} or re.fullmatch(r"\x1b(?:\[|O)[ABCD]", data):
        return True
    if data.startswith("\x1b[200~"):
        # A long paste arrives as several direct-input receipts.
        data = data[6:].removesuffix("\x1b[201~")
    return bool(data) and all(ch in "\t\r\n" or (ord(ch) >= 32 and not 127 <= ord(ch) <= 159) for ch in data)


class InputState:
    """Keep only flags, never the typed text, including for hidden input."""

    def __init__(self):
        self.pending = False
        self.pasting = False
        self.uncertain = False
        self.smart_handoff = False
        self.frame_end = 0
        self.alternate = False
        self.screen_prefix = self.paste_prefix = ""
        self._mode = 0
        self._has_alternate = False
        self.output_revision = self.review_serial = 0

    def output(self, data):
        """Stream DECSET/DECRST, retaining only parser states across PTY reads."""
        self.output_revision += 1
        pos = 0
        while pos < len(data):
            if not self.screen_prefix:
                start = _CONTROL_START.search(data, pos)
                if not start:
                    return
                pos = start.start()
            ch = data[pos]
            pos += 1
            if ch == "\x1b":
                self.screen_prefix = "escape"
            elif ch == "\x9b" or (self.screen_prefix == "escape" and ch == "["):
                self.screen_prefix = "csi"
            elif self.screen_prefix == "csi" and ch == "?":
                self.screen_prefix = "private"
                self._mode, self._has_alternate = 0, False
            elif self.screen_prefix == "private" and "0" <= ch <= "9":
                # Never buffer arbitrary numeric parameters, even across a
                # long split sequence. -1 rules out the current parameter.
                mode = self._mode * 10 + int(ch)
                self._mode = mode if mode in _MODE_PREFIXES else -1
            elif self.screen_prefix == "private" and ch == ";":
                self._has_alternate |= self._mode in _ALTERNATE_MODES
                self._mode = 0
            elif (ch < " " or ch == "\x7f") and ch not in "\x18\x1a":
                continue
            else:
                if (self.screen_prefix == "private" and ch in "hl"
                        and (self._has_alternate or self._mode in _ALTERNATE_MODES)):
                    self.alternate = ch == "h"
                self.screen_prefix = ""

    def sent(self, data, *, framed):
        if framed:
            self.pending = self.pasting = False
            self.paste_prefix = ""
            if data != "\x03":
                self.uncertain = False
                self.smart_handoff = False
            return
        # Newlines inside bracketed paste do not submit the editor's line.
        data = self.paste_prefix + data
        self.paste_prefix = _incomplete_escape(data, ("\x1b[200~", "\x1b[201~"))
        for marker in _PASTE.finditer(data):
            self.pasting = marker[1] == "200"
        if data:
            # Ctrl-C and Ctrl-U are requests, not proof the shell cleared the
            # line. Require a new shell prompt after them, as after Enter.
            self.pending = self.pasting or not data.endswith(("\r", "\n", "\x03", "\x15"))
            if not self.pasting and data.endswith(("\x03", "\x15")):
                self.uncertain = False

    def check_handoff(self, manager, session, record, *, confirmed=False):
        """Recheck before the first new Shell frame, including under the write lock.

        A developer's confirmation transfers control. It never authorizes a
        probe. An observed custom prompt still supports explicit --confirm-posix.
        Return True if a stale ready shell must first be attested again.
        """
        if not self.smart_handoff:
            return False
        reason, foreground = self.assess(manager, session, record)
        if reason is None:
            return False
        observed = record["cursor"] > record.get("last_input_cursor", 0)
        if (confirmed and observed and not self.pending and not self.pasting and not self.uncertain
                and not self.screen_prefix and not session.redactor.pending
                and foreground in {"unknown", "application"} and not session.profile and not record.get("command")):
            return True
        raise RemoteError("shell_not_ready",
                          "Observe this terminal. Have the developer clear any input or leave the foreground program. "
                          "Only after seeing an empty POSIX prompt, retry with --confirm-posix.",
                          {"session_id": session.id, "business_input": "not_sent",
                           "review_reason": reason, "foreground": foreground, "pending_input": self.pending})

    def assess(self, manager, session, record):
        """Return an optional review reason and a non-sensitive foreground category."""
        shell = record.get("shell", {})
        if shell.get("active_operation") or shell.get("state") in {"busy", "checking"}:
            return "foreground", "shell_command"
        if self.alternate:
            return "foreground", "alternate_screen"
        if (record.get("command") or session.profile) and record.get("state_label") != "outer_prompt_matched":
            return "foreground", "application"
        if self.uncertain or self.screen_prefix or session.redactor.pending:
            return "uncertain", "unknown"
        if self.pending or self.pasting:
            return "pending_input", "unknown"
        cursor = record["cursor"]
        # Only trust an offset recorded by the actual nonce verifier. A
        # trailer-looking string in subsequent output isn't a new receipt.
        last_input = record.get("last_input_cursor", 0)
        attested = shell.get("state") == "ready" and self.frame_end > last_input
        if attested and self.frame_end == cursor:
            return None, "shell"
        start = max(0, cursor - 2048, self.frame_end if attested else last_input)
        if start >= cursor:
            return "uncertain", "unknown"
        chunk = manager.store.read(session.id, offset=start, limit=2048)
        if chunk["gap"] or chunk["next_offset"] != cursor:
            return "uncertain", "unknown"
        tail = _DECORATION.sub("", chunk["data"])
        if attested and start == self.frame_end and not tail.strip(" \r\n\t"):
            return None, "shell"
        prompt = terminal_prompt(tail)
        if prompt in {"login", "application", "management_cli"}:
            return "foreground", prompt
        if shell.get("state") == "lost" and shell.get("reason") not in {"raw_input_sent", "explicit_interrupt"}:
            return "uncertain", "unknown"
        if prompt == "shell_candidate" and _PLAIN_PROMPT.search(tail):
            return None, "shell"
        return "uncertain", "unknown"


def reserved(manager, session, record):
    """Queued work must not lose its lease, even before the first byte is sent."""
    if (session.deferred_claim or session.handoff_waiters or record.get("handoff", {}).get("requests")
            or session.leave_task and not session.leave_task.done()
            or manager.shared_terminal.locked_target(record["target"]).locked()):
        return True
    if any(sid == session.id and not task.done() for task, sid in manager.control_observers.items()):
        return True
    for tasks in (manager.step_tasks, manager.shell_commands.waiters):
        if any(not task.done() and manager.store.get(key).get("session_id") == session.id
               for key, task in tasks.items()):
            return True
    return False

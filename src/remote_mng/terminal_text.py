"""Derive searchable text from a terminal transcript without changing its raw cursor."""

import re


# Select Graphic Rendition changes formatting without moving the cursor.
# Keep other controls, including carriage returns and cursor movement, so
# matching cannot join text that was written at unrelated screen positions.
_RENDITION = re.compile(r"(?:\x1b\[|\x9b)[0-9:;]*m")


def normalize_terminal_text(raw: str) -> str:
    return _RENDITION.sub("", raw)

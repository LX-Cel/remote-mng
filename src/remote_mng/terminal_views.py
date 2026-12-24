"""Short-lived hints from visible console tabs. These never grant input rights."""

import time

from .errors import RemoteError


class TerminalViews:
    visible_seconds = 12
    # Keep ordering evidence beyond the lifetime of a visible selection.
    # Do not retain an expired session identifier just to fence late packets.
    revision_seconds = 300

    def __init__(self):
        self._tabs = {}

    def _prune(self):
        now = time.monotonic()
        for tab, (revision, sid, seen) in list(self._tabs.items()):
            if seen + self.revision_seconds <= now:
                del self._tabs[tab]
            elif sid and seen + self.visible_seconds <= now:
                self._tabs[tab] = (revision, None, seen)
        return now

    def report(self, tab, session_id, revision, peer_id=None):
        if type(revision) is not int or not 1 <= revision < 2**53:
            raise RemoteError("invalid_params", "A positive view revision is required")
        now = self._prune()
        if tab not in self._tabs and len(self._tabs) >= 128:
            inactive = [(seen, key) for key, (_, sid, seen) in self._tabs.items() if not sid]
            if not inactive:
                raise RemoteError("busy", "Too many terminal views")
            del self._tabs[min(inactive)[1]]
        # Remember a cleared view until expiry. A delayed report from the
        # previously selected session must not undo a navigation in this tab.
        if tab not in self._tabs or revision > self._tabs[tab][0]:
            # Split panes are a single view revision. Never briefly promote one
            # of two visible devices because their requests arrived out of order.
            self._tabs[tab] = (revision, tuple(sid for sid in (session_id, peer_id) if sid), now)

    def current(self):
        self._prune()
        return {"ids": sorted({sid for _, ids, _ in self._tabs.values() for sid in (ids or ())})}

"""Opt-in extension host. Importing this package never executes installed code."""

from .protocol import API_VERSION as API_VERSION


def revision(home):
    from ..identity import DISTRIBUTION
    base = DISTRIBUTION["version"] if DISTRIBUTION and DISTRIBUTION["extensions"] else ""
    try:
        return base + "/" + str((home / "extensions/active.json").stat().st_mtime_ns)
    except OSError:
        return base

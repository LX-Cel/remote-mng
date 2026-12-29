"""PyInstaller entry point; the same CLI handles foreground and daemon modes."""
import multiprocessing
import sys
from pathlib import Path


def _prepare_optional_windows_ui():
    if sys.platform != "win32" or not hasattr(sys, "_MEIPASS"):
        return
    # AsyncSSH optionally loads MFC for Pageant window discovery. Its native
    # loader aborts the entire process, before Python can handle ImportError,
    # when the module path reaches MAX_PATH. Keep the Windows OpenSSH agent,
    # file APIs and explicit keys available in long project Skill caches.
    library = Path(sys._MEIPASS) / "pythonwin" / "win32ui.pyd"
    if len(str(library).encode("utf-16-le")) >= 2 * 260:
        sys.modules.setdefault("win32ui", None)


_prepare_optional_windows_ui()

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from remote_mng.cli import main

    raise SystemExit(main())

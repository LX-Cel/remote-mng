"""Local files and stable shell binding of a managed standalone installation."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import uuid

from .errors import RemoteError


INSTALL_MARKER = ".remote-mng-install.json"
STABLE_SHELL_LAUNCHER = Path("bin/rmg")


def safe_install_path(path):
    for item in (*reversed(path.parents), path):
        try:
            info = item.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400):
            raise RemoteError("unsafe_install_path", "Installation paths cannot contain symbolic links or reparse points",
                              {"path": str(item)})


def write_install_json(path, data, *, max_bytes=None, replace=None):
    safe_install_path(path)
    temporary = path.with_name(f".{path.name}-{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as out:
            json.dump(data, out, indent=2, ensure_ascii=False)
            out.write("\n")
            out.flush()
            if max_bytes is not None and out.tell() > max_bytes:
                raise RemoteError("invalid_update_record", "Update metadata exceeded the local receipt size limit")
            os.fsync(out.fileno())
        temporary.chmod(0o600)
        (replace or os.replace)(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def read_install_marker(root):
    path = root / INSTALL_MARKER
    safe_install_path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Installation marker must be a JSON object")
    return data


def bound_shell_launcher(binding):
    if not isinstance(binding, list):
        return None
    match binding:
        case [str(selected)] | ["/bin/sh", str(selected)]:
            launcher = Path(selected)
            return launcher if launcher.parts[-2:] == STABLE_SHELL_LAUNCHER.parts else None
        case _:
            return None

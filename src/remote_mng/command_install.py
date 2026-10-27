"""User-scoped CLI discovery for standalone installations.

The versioned application stays behind its stable pointer. Shell integration
only exposes owned command wrappers and never needs administrator privileges.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile

from .errors import RemoteError

_BEGIN = "# >>> remote-mng command >>>"
_END = "# <<< remote-mng command <<<"


def _digest(value):
    return hashlib.sha256(value).hexdigest()


def _windows_profile():
    # HOME/USERPROFILE may be redirected by an isolated installer validation.
    # HKCU is still the real user in that case: never touch its environment.
    import ctypes
    buffer = ctypes.create_unicode_buffer(32768)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 0x28, None, 0, buffer) != 0:
        raise OSError("Cannot identify the Windows user profile")
    return Path(buffer.value)


def _windows_path(directory, profile):
    import winreg
    if profile.resolve() != _windows_profile().resolve():
        return {"state": "isolated", "path_updated": False,
                "message": "An isolated user profile was detected; the real Windows user PATH was left unchanged."}
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, "Environment", 0,
                           winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as key:
        try:
            previous, kind = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            previous, kind = "", winreg.REG_EXPAND_SZ
        if not isinstance(previous, str) or kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
            raise OSError("The user PATH has an unsupported registry type")
        def normalize(item):
            return os.path.normcase(os.path.normpath(os.path.expandvars(item.strip('"'))))
        present = any(normalize(item) == normalize(str(directory)) for item in previous.split(";") if item)
        if not present:
            winreg.SetValueEx(key, "Path", 0, kind, str(directory) + (";" + previous if previous else ""))
    if not present:
        _notify_windows_environment()
    return {"state": "ready", "path_updated": not present, "scope": "current_user"}


def _notify_windows_environment():
    try:
        import ctypes
        function = ctypes.windll.user32.SendMessageTimeoutW
        function.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_wchar_p,
                             ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_size_t)]
        function.restype = ctypes.c_ssize_t
        result = ctypes.c_size_t()
        function(0xffff, 0x001A, 0, "Environment", 0x0002, 3000, ctypes.byref(result))
    except (OSError, AttributeError):
        pass  # Existing terminal processes must be restarted in either case.


def _profile_block(path, block, recorded):
    from .distribution import _safe_path
    _safe_path(path)
    original = path.read_bytes() if path.exists() else b""
    begin, end = _BEGIN.encode(), _END.encode()
    if begin in original or end in original:
        if original.count(begin) != 1 or original.count(end) != 1:
            raise RemoteError("command_integration_conflict", "A shell PATH block has conflicting markers", {"path": str(path)})
        start = original.index(begin)
        stop = original.index(end) + len(end)
        existing = original[start:stop]
        if existing != block and recorded.get(str(path)) != _digest(existing):
            raise RemoteError("command_integration_conflict", "A shell PATH block was customized and was preserved", {"path": str(path)})
        updated = original[:start] + block + original[stop:]
    else:
        updated = original + (b"\n" if original and not original.endswith(b"\n") else b"") + block + b"\n"
    return original, updated


def _posix_path(directory, profile, recorded):
    from .distribution import _safe_path
    quoted = shlex.quote(str(directory))
    block = (f'{_BEGIN}\ncase ":$PATH:" in\n  *:{quoted}:*) ;;\n'
             f'  *) export PATH={quoted}:"$PATH" ;;\nesac\n{_END}').encode()
    files = [profile / ".profile", profile / ".bashrc", profile / ".zprofile", profile / ".zshrc"]
    # A pre-existing Bash login file takes precedence over .profile.
    files += [path for path in (profile / ".bash_profile", profile / ".bash_login") if path.exists()]
    zhome = Path(os.environ.get("ZDOTDIR", profile)).expanduser().absolute()
    if zhome != profile:
        files += [zhome / ".zprofile", zhome / ".zshrc"]
    fish = Path(os.environ.get("XDG_CONFIG_HOME", profile / ".config")) / "fish/conf.d/remote-mng.fish"
    # Fish quoting is deliberately separate from POSIX shell quoting.
    fq = "'" + str(directory).replace("\\", "\\\\").replace("'", "\\'") + "'"
    fish_block = (f"{_BEGIN}\nif not contains -- {fq} $PATH\n    set -gx PATH {fq} $PATH\nend\n{_END}").encode()
    writes = [(path, *_profile_block(path, block, recorded), block) for path in dict.fromkeys(files)]
    writes.append((fish, *_profile_block(fish, fish_block, recorded), fish_block))
    changed = []
    for path, old, new, owned in writes:
        _safe_path(path.parent)
        if new != old:
            path.parent.mkdir(parents=True, exist_ok=True)
            if (path.read_bytes() if path.exists() else b"") != old:
                raise RemoteError("command_integration_conflict", "A shell profile changed during setup; it was preserved", {"path": str(path)})
            mode = path.stat().st_mode if path.exists() else 0o600
            # Keep an intact profile even if a write fails. Existing bytes and
            # permissions outside the owned block are preserved.
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".rmg-path-", delete=False) as stream:
                temporary = Path(stream.name)
                try:
                    stream.write(new)
                    stream.flush()
                    os.fsync(stream.fileno())
                except BaseException:
                    temporary.unlink(missing_ok=True)
                    raise
            try:
                temporary.chmod(mode)
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
            changed.append(str(path))
        recorded[str(path)] = _digest(owned)
    return {"state": "ready", "path_updated": bool(changed), "scope": "current_user",
            "shell_files": [str(path) for path, *_ in writes], "changed_files": changed}


def install_command(root):
    """Expose `rmg` and `remote-mng`; report failures without undoing the app.

    The installer invokes this only after successful installation/activation.
    Direct callers and tests must use a dedicated personal profile as well as a
    dedicated install directory. Windows redirection is explicitly detected.
    """
    from .distribution import _json, _safe_path
    root = Path(root).absolute()
    directory = root / "commands"
    record_path = root / ".remote-mng-command.json"
    result = {"command": "rmg ui", "alias": "remote-mng ui", "directory": str(directory),
              "restart_terminal": True,
              "fallback": str(root / "bin" / ("Open remote-mng.cmd" if os.name == "nt" else "open-console.sh"))}
    try:
        _safe_path(record_path)
        recorded = json.loads(record_path.read_text(encoding="utf-8")) if record_path.exists() else {}
        marker = json.loads((root / ".remote-mng-install.json").read_text(encoding="utf-8"))
        home = str(Path(marker["home"]).absolute())
        profile = Path.home().absolute()
        if any(char in str(directory) for char in (os.pathsep, "\r", "\n")):
            raise RemoteError("command_integration_path", "The installation path cannot be represented as a PATH entry")
        _safe_path(directory)
        directory.mkdir(mode=0o700, exist_ok=True)
        if os.name == "nt":
            # cmd keeps stdin and CLI arguments intact (including `--file -`).
            # Only a numeric, validated pointer enters the executable path.
            payload = ('@echo off\r\nsetlocal DisableDelayedExpansion\r\n'
                'for /f "tokens=2 delims=:" %%C in (\'call "%SystemRoot%\\System32\\chcp.com"\') do set "RMG_CODEPAGE=%%C"\r\n'
                '"%SystemRoot%\\System32\\chcp.com" 65001 >nul\r\nset "RMG_VERSION="\r\n'
                # FINDSTR /x rejects LF-only input, including the production
                # atomic pointer. MORE normalizes it before strict validation.
                'for /f "delims=" %%V in (\'call "%SystemRoot%\\System32\\more.com" "%~dp0..\\current-version" '
                '^| "%SystemRoot%\\System32\\findstr.exe" /r /x '
                '"[0-9][0-9]*\\.[0-9][0-9]*\\.[0-9][0-9]*"\') do set "RMG_VERSION=%%V"\r\n'
                'if not defined RMG_VERSION goto invalid_pointer\r\n'
                f'"%~dp0..\\versions\\%RMG_VERSION%\\rmg.exe" --home "{home.replace("%", "%%")}" %*\r\n'
                'set "RMG_EXIT=%ERRORLEVEL%"\r\ngoto finished\r\n:invalid_pointer\r\n'
                'echo Invalid remote-mng release pointer 1>&2\r\nset "RMG_EXIT=2"\r\n:finished\r\n'
                'if defined RMG_CODEPAGE "%SystemRoot%\\System32\\chcp.com" %RMG_CODEPAGE% >nul\r\n'
                'exit /b %RMG_EXIT%\r\n').encode("utf-8")
            payloads = {name + ".cmd": payload for name in ("rmg", "remote-mng")}
        else:
            payload = ("#!/bin/sh\nset -eu\n"
                       f"exec /bin/sh {shlex.quote(str(root / 'bin/rmg'))} --home {shlex.quote(home)} \"$@\"\n").encode()
            payloads = {name: payload for name in ("rmg", "remote-mng")}
        for name, payload in payloads.items():
            path = directory / name
            _safe_path(path)
            if path.exists() and path.read_bytes() != payload and recorded.get("commands", {}).get(name) != _digest(path.read_bytes()):
                raise RemoteError("command_integration_conflict", "A CLI wrapper was customized and was preserved", {"path": str(path)})
        for name, payload in payloads.items():
            path = directory / name
            if not path.exists() or path.read_bytes() != payload:
                path.write_bytes(payload)
                path.chmod(0o755)
        blocks = recorded.get("shell_blocks", {})
        status = _windows_path(directory, profile) if os.name == "nt" else _posix_path(directory, profile, blocks)
        _json(record_path, {"format": 1, "commands": {name: _digest(data) for name, data in payloads.items()},
                            "shell_blocks": blocks, "directory": str(directory)})
        return {**result, **status}
    except (OSError, ValueError, KeyError, RemoteError) as exc:
        return {**result, "state": "attention", "path_updated": False,
                "message": str(exc), "error_code": getattr(exc, "code", "command_integration_failed")}


def integrate_bound_command(home, binding):
    """Also cover old updater workers activating this newer frozen candidate.

    An ordinary `setup`, source install or isolated preflight has no verified
    stable binding into the executing installation and must not change PATH.
    During upgrade the old worker has already selected the candidate pointer;
    the previous marker still supplies the installation's unchanged state home.
    """
    if not getattr(sys, "frozen", False) or not home or not isinstance(binding, list):
        return None
    selected = binding[0] if len(binding) == 1 else binding[1] if len(binding) == 2 and binding[0] == "/bin/sh" else None
    if not isinstance(selected, str):
        return None
    launcher = Path(selected)
    if not launcher.is_absolute() or launcher.name != "rmg" or launcher.parent.name != "bin":
        return None
    from . import __version__
    from .distribution import _manifest, _safe_path, installation_status
    root = launcher.parent.parent
    try:
        _safe_path(launcher)
        state = installation_status(root)
        if not state["installed"] or state["current_version"] != __version__:
            return None
        marker = json.loads((root / ".remote-mng-install.json").read_text(encoding="utf-8"))
        if Path(marker["home"]).resolve() != Path(home).resolve():
            return None
        directory = root / "versions" / __version__
        manifest = _manifest(directory)
        if Path(sys.executable).resolve() != (directory / manifest["executable"]).resolve():
            return None
    except (OSError, ValueError, KeyError, RemoteError):
        return None
    return install_command(root)

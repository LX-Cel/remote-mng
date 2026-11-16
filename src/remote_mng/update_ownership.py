"""Local OS evidence for the owner of a journaled update."""
import os
from pathlib import Path
import time

from filelock import FileLock, Timeout


def process_stamp(pid):
    if type(pid) is not int or pid <= 0:
        return None
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
            kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
            handle = kernel.OpenProcess(0x1000, False, pid)
            if not handle:
                return None
            try:
                values = [wintypes.FILETIME() for _ in range(4)]
                if kernel.GetProcessTimes(handle, *(ctypes.byref(value) for value in values)):
                    return f"{values[0].dwHighDateTime:08x}{values[0].dwLowDateTime:08x}"
            finally:
                kernel.CloseHandle(handle)
        else:
            fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            if fields[0] != "Z":
                return f"{boot}/{int(fields[19])}"
    except (OSError, UnicodeError, ValueError, IndexError, OverflowError):
        pass
    return None


def worker_locked(directory):
    lock = directory / "worker.lock"
    if not lock.exists():
        return False
    try:
        with FileLock(str(lock), timeout=0):
            return False
    except (OSError, Timeout):
        return True


def _legacy_owner(directory, record, pid):
    if not worker_locked(directory):
        return False
    stamp = process_stamp(pid)
    if not stamp:
        return False
    try:
        if os.name == "nt":
            started = int(stamp, 16) / 10_000_000 - 11_644_473_600
        else:
            boot = next(line for line in Path("/proc/stat").read_text().splitlines() if line.startswith("btime "))
            started = int(boot.split()[1]) + int(stamp.split("/")[1]) / os.sysconf("SC_CLK_TCK")
        # procfs boot time is integral seconds. The process owning a legacy
        # receipt must have existed when that receipt last recorded progress.
        return started <= record.get("updated_at", record["created_at"]) + 1
    except (OSError, ValueError, IndexError, StopIteration):
        return False


def observe_worker(directory, record, running):
    """Return live owner and protected handoff/launch status independently."""
    pid = record.get("pid")
    live = bool(pid and running(pid))
    expected = record.get("worker_started")
    owner = live and (process_stamp(pid) == expected if expected else _legacy_owner(directory, record, pid))
    # Before the first receipt or during the source-to-frozen handoff the child
    # may be scheduled after its parent. After that window the OS lock wins.
    launching = record["state"] in {"queued", "handoff"} and (
        time.time() - record.get("updated_at", record["created_at"]) < 30
    )
    return owner, launching

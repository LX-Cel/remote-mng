"""Creation-stamped local process cleanup shared by workflows and updates."""
import ctypes
import os
from pathlib import Path
import signal

from . import linux_pidfd
from .errors import RemoteError
from .update_ownership import process_stamp


def signal_process(identity, *, force=False):
    pid = identity["pid"]
    if os.name == "nt":
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        kernel.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        handle = kernel.OpenProcess(0x1000 | 0x0001 | 0x00100000, False, pid)
        if not handle:
            if process_stamp(pid) is None:
                return
            raise RemoteError("update_manager_stop_failed", "The selected manager process could not be opened")
        try:
            values = [wintypes.FILETIME() for _ in range(4)]
            if not kernel.GetProcessTimes(handle, *(ctypes.byref(value) for value in values)):
                raise RemoteError("update_manager_identity", "The manager start time could not be verified")
            stamp = f"{values[0].dwHighDateTime:08x}{values[0].dwLowDateTime:08x}"
            if stamp != identity["started"]:
                raise RemoteError("update_manager_identity", "The selected manager process has changed")
            if kernel.WaitForSingleObject(handle, 0) == 0:
                return
            if not kernel.TerminateProcess(handle, 1):
                winerror = ctypes.get_last_error()
                # Another owner may already have requested termination (for
                # example a venv redirector's kill-on-close Job). The process
                # remains unsignaled until Windows finishes pending I/O cleanup.
                # Only completion on this verified handle confirms it is gone.
                if kernel.WaitForSingleObject(handle, 5000) == 0:
                    return
                raise RemoteError("update_manager_stop_failed", "The selected local process did not terminate",
                                  {"pid": pid, "winerror": winerror})
        finally:
            kernel.CloseHandle(handle)
        return
    # pidfds address a process instance even if the numeric PID is reused.
    try:
        with linux_pidfd.pinned_process(pid) as send:
            if process_stamp(pid) != identity["started"]:
                raise RemoteError("update_manager_identity", "The selected manager process has changed")
            send(signal.SIGKILL if force else signal.SIGTERM)
    except ProcessLookupError:
        return
    except OSError:
        raise RemoteError("update_manager_identity", "This system cannot securely address the selected manager process") from None


def process_identity(pid):
    """Read parent and creation time from the same process instance."""
    if os.name != "nt":
        try:
            fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            if fields[0] != "Z":
                return {"pid": pid, "parent": int(fields[1]), "started": f"{boot}/{int(fields[19])}"}
        except (OSError, ValueError, IndexError):
            pass
        return None
    from ctypes import wintypes
    class BasicInformation(ctypes.Structure):
        _fields_ = [("reserved", ctypes.c_void_p), ("peb", ctypes.c_void_p),
                    ("reserved2", ctypes.c_void_p * 2), ("pid", ctypes.c_size_t), ("parent", ctypes.c_size_t)]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    native = ctypes.WinDLL("ntdll")
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    native.NtQueryInformationProcess.argtypes = (wintypes.HANDLE, wintypes.ULONG, ctypes.c_void_p,
                                                wintypes.ULONG, ctypes.POINTER(wintypes.ULONG))
    native.NtQueryInformationProcess.restype = wintypes.LONG
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        values, basic = [wintypes.FILETIME() for _ in range(4)], BasicInformation()
        if (not kernel.GetProcessTimes(handle, *(ctypes.byref(value) for value in values))
                or native.NtQueryInformationProcess(handle, 0, ctypes.byref(basic), ctypes.sizeof(basic), None) != 0):
            return None
        stamp = f"{values[0].dwHighDateTime:08x}{values[0].dwLowDateTime:08x}"
        return {"pid": pid, "parent": int(basic.parent), "started": stamp}
    finally:
        kernel.CloseHandle(handle)


def _windows_process_ids():
    """Read just the local PID set. The caller verifies each process identity separately."""
    from ctypes import wintypes

    query = ctypes.WinDLL("kernel32", use_last_error=True).K32EnumProcesses
    query.argtypes = (ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    query.restype = wintypes.BOOL
    capacity = 1024
    details = {"stage": "local_executions"}
    while capacity <= 1 << 20:
        pids = (wintypes.DWORD * capacity)()
        size = ctypes.sizeof(pids)
        used = wintypes.DWORD()
        if not query(pids, size, ctypes.byref(used)):
            details["winerror"] = ctypes.get_last_error()
            break
        # EnumProcesses does not otherwise signal a truncated snapshot.
        if used.value == size:
            capacity *= 2
            continue
        count, remainder = divmod(used.value, ctypes.sizeof(wintypes.DWORD))
        if remainder or not 0 < count < capacity:
            break
        return pids[:count]
    raise RemoteError("update_manager_identity", "Windows could not provide a complete local process list", details)


def capture_descendants(identity):
    """Capture descendants while their original manager identity is verified."""
    if os.name == "nt":
        pids = _windows_process_ids()
    else:
        pids = [int(path.name) for path in Path("/proc").iterdir() if path.name.isdigit()]
    processes = {pid: value for pid in pids if (value := process_identity(pid))}
    if processes.get(identity["pid"], {}).get("started") != identity["started"]:
        raise RemoteError("update_manager_identity", "The manager changed during local execution inspection")
    found, frontier = [], {identity["pid"]}
    while frontier:
        frontier = {pid for pid, value in processes.items() if value["parent"] in frontier and pid != os.getpid()
                    and _created_after(value, processes[value["parent"]])}
        for pid in frontier:
            found.append({"pid": pid, "started": processes[pid]["started"]})
    if process_stamp(identity["pid"]) != identity["started"]:
        raise RemoteError("update_manager_identity", "The manager changed during local execution cleanup")
    return found


def _created_after(child, parent):
    if os.name == "nt":
        return int(child["started"], 16) >= int(parent["started"], 16)
    return int(child["started"].split("/")[1]) >= int(parent["started"].split("/")[1])



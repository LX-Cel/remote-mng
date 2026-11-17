"""Creation-stamped local process cleanup shared by workflows and updates."""
import ctypes
import json
import os
from pathlib import Path
import signal
import subprocess

from .errors import RemoteError
from .runtime import external_environment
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
        descriptor = os.pidfd_open(pid)
    except ProcessLookupError:
        return
    except (AttributeError, OSError):
        raise RemoteError("update_manager_identity", "This system cannot securely address the selected manager process") from None
    try:
        if process_stamp(pid) != identity["started"]:
            raise RemoteError("update_manager_identity", "The selected manager process has changed")
        signal.pidfd_send_signal(descriptor, signal.SIGKILL if force else signal.SIGTERM)
    except ProcessLookupError:
        pass
    finally:
        os.close(descriptor)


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


def capture_descendants(identity):
    """Capture descendants while their original manager identity is verified."""
    if os.name == "nt":
        powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command",
                                 "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId | ConvertTo-Json -Compress"],
                                capture_output=True, check=True, timeout=10, env=external_environment(),
                                creationflags=subprocess.CREATE_NO_WINDOW)
        pids = [row["ProcessId"] for row in json.loads(result.stdout)]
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



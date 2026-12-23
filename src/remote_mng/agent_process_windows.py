"""Native Windows pipes and ConPTY with atomic kill-on-close Job membership."""
from contextlib import ExitStack, contextmanager
import ctypes as C
from ctypes import wintypes as W
import msvcrt
import os
from pathlib import Path
import subprocess
import sys
import threading

_KERNEL = C.WinDLL("kernel32", use_last_error=True)
_LAUNCH_LOCK = threading.Lock()
_SIZE = C.c_size_t
_HANDLE = W.HANDLE
_POINTER = C.c_void_p
_PSEUDOCONSOLE = 0x20016
_HANDLE_LIST = 0x20002
_JOB_LIST = 0x2000D
_KILL_ON_JOB_CLOSE = 0x2000


class _Startup(C.Structure):
    _fields_ = [
        ("cb", W.DWORD), ("reserved", W.LPWSTR), ("desktop", W.LPWSTR), ("title", W.LPWSTR),
        ("x", W.DWORD), ("y", W.DWORD), ("width", W.DWORD), ("height", W.DWORD),
        ("cols", W.DWORD), ("rows", W.DWORD), ("fill", W.DWORD), ("flags", W.DWORD),
        ("show", W.WORD), ("reserved_size", W.WORD), ("reserved2", _POINTER),
        ("stdin", _HANDLE), ("stdout", _HANDLE), ("stderr", _HANDLE), ("attributes", _POINTER),
    ]


class _ProcessInfo(C.Structure):
    _fields_ = [("process", _HANDLE), ("thread", _HANDLE), ("pid", W.DWORD), ("tid", W.DWORD)]


class _JobLimits(C.Structure):
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, including the six 64-bit I/O counters.
    _fields_ = [
        ("process_time", C.c_int64), ("job_time", C.c_int64), ("flags", W.DWORD),
        ("min", _SIZE), ("max", _SIZE), ("processes", W.DWORD), ("affinity", _SIZE),
        ("priority", W.DWORD), ("scheduling", W.DWORD), ("io", C.c_uint64 * 6),
        ("process_memory", _SIZE), ("job_memory", _SIZE), ("peak_process", _SIZE), ("peak_job", _SIZE),
    ]


class _Coord(C.Structure):
    _fields_ = [("x", W.SHORT), ("y", W.SHORT)]


def _api(name, result, *args):
    fn = getattr(_KERNEL, name)
    fn.restype, fn.argtypes = result, args
    return fn


_job = _api("CreateJobObjectW", _HANDLE, _POINTER, W.LPCWSTR)
_limit = _api("SetInformationJobObject", W.BOOL, _HANDLE, W.INT, _POINTER, W.DWORD)
_terminate = _api("TerminateJobObject", W.BOOL, _HANDLE, W.UINT)
_close = _api("CloseHandle", W.BOOL, _HANDLE)
_wait = _api("WaitForSingleObject", W.DWORD, _HANDLE, W.DWORD)
_result = _api("GetExitCodeProcess", W.BOOL, _HANDLE, _POINTER)
_init = _api("InitializeProcThreadAttributeList", W.BOOL, _POINTER, W.DWORD, W.DWORD, _POINTER)
_add = _api("UpdateProcThreadAttribute", W.BOOL, _POINTER, W.DWORD, _SIZE, _POINTER,
            _SIZE, _POINTER, _POINTER)
_delete = _api("DeleteProcThreadAttributeList", None, _POINTER)
_create = _api("CreateProcessW", W.BOOL, W.LPCWSTR, W.LPWSTR, _POINTER, _POINTER,
               W.BOOL, W.DWORD, _POINTER, W.LPCWSTR, _POINTER, _POINTER)


def _checked(value):
    if not value:
        raise C.WinError(C.get_last_error())
    return value


def _console(cols, rows, incoming, outgoing):
    if not hasattr(_KERNEL, "CreatePseudoConsole"):
        raise OSError("Interactive Agents require Windows 10 1809 or newer")
    create = _api("CreatePseudoConsole", W.LONG, _Coord, _HANDLE, _HANDLE, W.DWORD, _POINTER)
    handle = _HANDLE()
    status = create(_Coord(cols, rows), incoming, outgoing, 0, C.byref(handle))
    if status < 0:
        raise C.WinError(status)
    return handle


def _release_console(handle):
    _api("ClosePseudoConsole", None, _HANDLE)(handle)


@contextmanager
def _external_program():
    # PyInstaller changes the DLL directory inherited by native programs. Limit
    # the process-wide reset to CreateProcess and always restore the old value.
    if not getattr(sys, "frozen", False):
        yield
        return
    get = _api("GetDllDirectoryW", W.DWORD, W.DWORD, W.LPWSTR)
    set_dll = _api("SetDllDirectoryW", W.BOOL, W.LPCWSTR)
    previous = C.create_unicode_buffer(32768)
    get(len(previous), previous)
    _checked(set_dll(None))
    try:
        yield
    finally:
        _checked(set_dll(previous.value or None))


def _launch(argv, cwd, env, job, handles, console):
    startup, info = _Startup(), _ProcessInfo()
    startup.cb = C.sizeof(startup)
    size = _SIZE()
    count = 1 + bool(console) + bool(handles)
    _init(None, count, 0, C.byref(size))
    attributes = C.create_string_buffer(size.value)
    _checked(_init(attributes, count, 0, C.byref(size)))
    try:
        startup.attributes = C.addressof(attributes)
        flags = 0x80000 | 0x400  # EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT
        jobs = (_HANDLE * 1)(job)
        _checked(_add(attributes, 0, _JOB_LIST, jobs, C.sizeof(jobs), None, None))
        # Explicitly pass NULL stdio in terminal mode. Otherwise redirected
        # daemon handles may win over the child's attached console.
        startup.flags = subprocess.STARTF_USESTDHANDLES
        if console:
            _checked(_add(attributes, 0, _PSEUDOCONSOLE, console, C.sizeof(_HANDLE), None, None))
            if handles:
                startup.title = "Agent"
        else:
            flags |= subprocess.CREATE_NO_WINDOW
        inherited = list(dict.fromkeys(handles))
        if inherited:
            startup.stdin, startup.stdout, startup.stderr = handles
            stdio = (_HANDLE * len(inherited))(*inherited)
            _checked(_add(attributes, 0, _HANDLE_LIST, stdio, C.sizeof(stdio), None, None))
        if any(not key or "=" in key or "\0" in key or "\0" in value for key, value in env.items()):
            raise ValueError("Invalid Agent environment")
        block = "".join(f"{key}={env[key]}\0" for key in sorted(env, key=str.upper))
        environment = C.create_unicode_buffer(block + "\0")
        line = C.create_unicode_buffer(subprocess.list2cmdline(argv))
        with _LAUNCH_LOCK, ExitStack() as stack:
            for handle in inherited:
                os.set_handle_inheritable(handle, True)
                stack.callback(os.set_handle_inheritable, handle, False)
            with _external_program():
                _checked(_create(argv[0], line, None, None, bool(inherited), flags, environment,
                                 str(cwd), C.byref(startup), C.byref(info)))
        _close(info.thread)
        return info.process
    finally:
        _delete(attributes)


def _configure_utf8(job, console):
    # ConPTY transports UTF-8, but byte writes inside it still use the system
    # OEM code page. Configure only this new console, before the Agent starts.
    # No shell, user PATH, Agent credentials or visible chcp banner.
    directory = C.create_unicode_buffer(32768)
    length = _checked(_api("GetSystemDirectoryW", W.UINT, W.LPWSTR, W.UINT)(directory, len(directory)))
    if length >= len(directory):
        raise OSError("Windows system path too long")
    system = Path(directory.value)
    with open(os.devnull, "r+b") as null:
        handle = msvcrt.get_osfhandle(null.fileno())
        try:
            process = _launch([str(system / "chcp.com"), "65001"], system, {"SystemRoot": str(system.parent)},
                              job, [handle] * 3, console)
        except OSError as exc:
            # Unicode clients can still use the original console if the
            # utility is absent or blocked by policy (ERROR_ACCESS_DISABLED_BY_POLICY).
            if isinstance(exc, (FileNotFoundError, PermissionError)) or exc.winerror == 1260:
                return
            raise
    try:
        status = W.DWORD()
        if _wait(process, 5000) != 0:
            _terminate(job, 1)
            raise OSError("Windows terminal setup timed out")
        _checked(_result(process, C.byref(status)))
        if status.value:
            raise OSError("Cannot set the Windows terminal to UTF-8")
    finally:
        _close(process)


class Child:
    def __init__(self, argv, cwd, env, interactive, cols, rows):
        if Path(argv[0]).suffix.lower() not in (".exe", ".com"):
            raise ValueError("Select a native executable instead of a Windows shell script")
        self._job_lock = threading.Lock()
        self._console_lock = threading.Lock()
        self._console = None
        self.outputs = {}
        with ExitStack() as parent, ExitStack() as child:
            self._job = _checked(_job(None, None))
            parent.callback(self._release_job)
            limits = _JobLimits(flags=_KILL_ON_JOB_CLOSE)
            _checked(_limit(self._job, 9, C.byref(limits), C.sizeof(limits)))
            incoming, self._input = os.pipe()
            child.callback(os.close, incoming)
            parent.callback(self.close_input)
            self.outputs["stdout"], outgoing = os.pipe()
            child.callback(os.close, outgoing)
            parent.callback(os.close, self.outputs["stdout"])
            handles = [msvcrt.get_osfhandle(fd) for fd in (incoming, outgoing)]
            if interactive:
                self._console = _console(cols, rows, *handles)
                parent.callback(self._release_console)
                _configure_utf8(self._job, self._console)
                handles = []
            else:
                self.outputs["stderr"], error = os.pipe()
                child.callback(os.close, error)
                parent.callback(os.close, self.outputs["stderr"])
                handles.append(msvcrt.get_osfhandle(error))
            self._process = _launch(argv, cwd, env, self._job, handles, self._console)
            parent.callback(_close, self._process)
            self._resources = parent.pop_all()

    def read(self, fd):
        try:
            return os.read(fd, 16384)
        except BrokenPipeError:
            return b""

    def write(self, data):
        view = memoryview(data)
        while view:
            view = view[os.write(self._input, view):]

    def close_input(self):
        if self._input is not None:
            os.close(self._input)
            self._input = None

    def resize(self, cols, rows):
        with self._console_lock:
            if not self._console:
                raise BrokenPipeError()
            resize = _api("ResizePseudoConsole", W.LONG, _HANDLE, _Coord)
            status = resize(self._console, _Coord(cols, rows))
            if status < 0:
                raise C.WinError(status)

    def stop(self):
        with self._job_lock:
            if self._job:
                _checked(_terminate(self._job, 1))

    def _release_job(self):
        with self._job_lock:
            if self._job:
                _close(self._job)
                self._job = None

    def _release_console(self):
        with self._console_lock:
            if self._console:
                _release_console(self._console)
                self._console = None

    def wait(self):
        try:
            if _wait(self._process, 0xFFFFFFFF) != 0:
                raise C.WinError(C.get_last_error())
            code = W.DWORD()
            _checked(_result(self._process, C.byref(code)))
            return code.value
        finally:
            self._release_job()
            # ClosePseudoConsole can block until all output has drained. The
            # reader always runs on a separate worker, including during close().
            self._release_console()

    def close(self):
        self._resources.close()

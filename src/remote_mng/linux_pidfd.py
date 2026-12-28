"""Keep a Linux process pinned while its identity is checked and a signal is sent."""
from contextlib import contextmanager
import ctypes
import errno
from functools import partial
import os
import signal
import sys


def _bindings():
    if sys.platform != "linux":
        return None
    if hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
        return os.pidfd_open, signal.pidfd_send_signal

    # Some portable Python builds omit the wrappers even on a recent glibc.
    # Only resolve the same two interfaces from the already loaded C library.
    # Never retry a denied operation using a numeric PID.
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        acquire = libc.pidfd_open
        deliver = libc.pidfd_send_signal
    except (AttributeError, OSError):
        return None
    acquire.argtypes = (ctypes.c_int, ctypes.c_uint)
    deliver.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint)
    acquire.restype = deliver.restype = ctypes.c_int

    def checked(result):
        if result == -1:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))
        return result

    def open_fd(pid):
        return checked(acquire(pid, 0))

    def send_fd(fd, sig):
        checked(deliver(fd, sig, None, 0))

    return open_fd, send_fd


_operations = _bindings()


def available():
    return _operations is not None


@contextmanager
def pinned_process(pid):
    if _operations is None:
        raise OSError(errno.ENOSYS, "Linux process descriptors are unavailable")
    # ctypes would otherwise truncate a large integer to a different pid_t.
    if type(pid) is not int or not 0 < pid < 2**31:
        raise OSError(errno.EINVAL, "Invalid process ID")
    acquire, deliver = _operations
    fd = acquire(pid)
    try:
        yield partial(deliver, fd)
    finally:
        os.close(fd)

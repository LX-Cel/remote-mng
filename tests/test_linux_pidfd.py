"""Exercise both Python and libc pidfd support without targeting any unrelated process."""
import errno
import os
import signal
import subprocess
import sys

import pytest

from remote_mng import linux_pidfd
from remote_mng.errors import RemoteError
from remote_mng.process_ownership import signal_process
from remote_mng.update_ownership import process_stamp


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux process descriptors")


def test_libc_pidfd_checks_identity_and_pins_the_same_child(monkeypatch):
    monkeypatch.delattr(os, "pidfd_open", raising=False)
    monkeypatch.delattr(signal, "pidfd_send_signal", raising=False)
    bindings = linux_pidfd._bindings()
    if bindings is None:
        pytest.skip("System C library has no pidfd wrappers")
    monkeypatch.setattr(linux_pidfd, "_operations", bindings)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        started = process_stamp(child.pid)
        assert started
        with pytest.raises(RemoteError, match="changed"):
            signal_process({"pid": child.pid, "started": "different-process"}, force=True)
        assert child.poll() is None
        with linux_pidfd.pinned_process(child.pid) as send:
            send(0)
            signal_process({"pid": child.pid, "started": started})
            assert child.wait(timeout=5) == -signal.SIGTERM
            with pytest.raises(ProcessLookupError):
                send(0)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)


def test_unavailable_or_denied_pidfds_never_signal_by_number(monkeypatch):
    def unexpected(*args):
        pytest.fail("Unexpected signal or retry")

    def denied(pid):
        raise PermissionError(errno.EPERM, "Operation denied")

    monkeypatch.setattr(os, "kill", unexpected)
    monkeypatch.setattr(os, "pidfd_open", denied, raising=False)
    monkeypatch.setattr(signal, "pidfd_send_signal", unexpected, raising=False)
    monkeypatch.setattr(linux_pidfd.ctypes, "CDLL", unexpected)
    native = linux_pidfd._bindings()
    assert native == (denied, unexpected)
    identity = {"pid": os.getpid(), "started": process_stamp(os.getpid())}
    for bindings in (None, native):
        monkeypatch.setattr(linux_pidfd, "_operations", bindings)
        with pytest.raises(RemoteError) as exc:
            signal_process(identity)
        assert exc.value.code == "update_manager_identity"


def test_pidfd_rejects_truncated_pid_and_closes_on_failed_identity_check(monkeypatch):
    descriptors = []

    def acquire(pid):
        descriptors.append(os.open(os.devnull, os.O_RDONLY))
        return descriptors[-1]

    monkeypatch.setattr(linux_pidfd, "_operations", (acquire, lambda *_: None))
    with pytest.raises(OSError) as exc:
        with linux_pidfd.pinned_process(2**32 + os.getpid()):
            pytest.fail("Invalid PID was truncated")
    assert exc.value.errno == errno.EINVAL and not descriptors
    with pytest.raises(ProcessLookupError):
        with linux_pidfd.pinned_process(os.getpid()):
            raise ProcessLookupError
    assert len(descriptors) == 1
    with pytest.raises(OSError) as exc:
        os.fstat(descriptors[0])
    assert exc.value.errno == errno.EBADF

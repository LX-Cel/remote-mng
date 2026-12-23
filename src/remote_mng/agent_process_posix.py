"""POSIX pipe and PTY endpoints for an Agent in its own process group."""
from contextlib import ExitStack
import errno
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import termios
import threading
import time


class Child:
    def __init__(self, argv, cwd, env, interactive, cols, rows):
        self._lock = threading.Lock()
        self._end = None
        self._interactive = interactive
        self._line_bytes = 0
        self.outputs = {}
        with ExitStack() as parent, ExitStack() as child:
            if interactive:
                # setsid -c acquires the slave as controlling terminal before exec.
                # preexec_fn is unsafe in the multi-threaded management daemon.
                master, slave = os.openpty()
                child.callback(os.close, slave)
                parent.callback(os.close, master)
                termios.tcsetwinsize(master, (rows, cols))
                if sys.platform == "linux":
                    # Erase one UTF-8 character per Backspace in canonical mode.
                    # Python 3.11/3.12 don't expose Linux's IUTF8 flag.
                    attrs = termios.tcgetattr(slave)
                    attrs[0] |= getattr(termios, "IUTF8", 0x4000)
                    termios.tcsetattr(slave, termios.TCSANOW, attrs)
                env.setdefault("TERM", "xterm-256color")
                self._input = self.outputs["stdout"] = master
                incoming = outgoing = error = slave
                argv = ["/usr/bin/setsid", "--ctty", "--", *argv]
            else:
                incoming, self._input = os.pipe()
                child.callback(os.close, incoming)
                parent.callback(self.close_input)
                self.outputs["stdout"], outgoing = os.pipe()
                child.callback(os.close, outgoing)
                parent.callback(os.close, self.outputs["stdout"])
                self.outputs["stderr"], error = os.pipe()
                child.callback(os.close, error)
                parent.callback(os.close, self.outputs["stderr"])
            for fd in (*self.outputs.values(), self._input):
                os.set_blocking(fd, False)
            self._proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=incoming,
                                          stdout=outgoing, stderr=error, start_new_session=not interactive)
            self._resources = parent.pop_all()

    def read(self, fd):
        # Do not hang on an escaped process that retained a duplicate pipe.
        poll = select.poll()
        poll.register(fd, select.POLLIN)
        while self._end is None or time.monotonic() < self._end + 2:
            if poll.poll(100):
                try:
                    return os.read(fd, 16384)
                except BlockingIOError:
                    continue
                except OSError as exc:
                    if self._interactive and exc.errno == errno.EIO:  # Linux PTY EOF
                        return b""
                    raise
        raise OSError("An Agent worker retained the output stream")

    def accepts_input(self, data):
        # Linux n_tty discards bytes beyond 4095 while still reporting a
        # successful write. Check before sending *any* part of this request.
        # TUIs normally disable ICANON and can accept much larger pastes.
        flags = termios.tcgetattr(self._input)
        if not flags[3] & termios.ICANON:
            self._line_bytes = 0
            return True
        if flags[0] & termios.IGNCR:
            data = data.replace(b"\r", b"")
        convert = b"\r" if flags[0] & termios.INLCR else b"\n"
        convert += b"\n" if flags[0] & termios.ICRNL else b"\r"
        lines = data.translate(bytes.maketrans(b"\n\r", convert)).split(b"\n")
        if self._line_bytes + len(lines[0]) > 4095 or any(len(line) > 4095 for line in lines[1:]):
            return False
        self._line_bytes = len(lines[-1]) + (self._line_bytes if len(lines) == 1 else 0)
        return True

    def write(self, data):
        poll = select.poll()
        poll.register(self._input, select.POLLOUT)
        view = memoryview(data)
        while view:
            if self._end is not None:
                raise BrokenPipeError()
            if poll.poll(100):
                try:
                    view = view[os.write(self._input, view):]
                except BlockingIOError:
                    continue

    def close_input(self):
        if self._input is not None:
            os.close(self._input)
            self._input = None

    def resize(self, cols, rows):
        termios.tcsetwinsize(self._input, (rows, cols))

    def _terminate_group(self):
        try:
            os.killpg(self._proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            # Interactive launch can be cancelled before setsid(2).
            try:
                os.kill(self._proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def _terminate_subgroups(self):
        # Job-control CLIs may have put workers into separate foreground groups.
        # The unreaped leader still reserves our unique session ID. Check that
        # ID again on a pinned process before touching anything outside killpg.
        if not hasattr(os, "pidfd_open"):
            return
        for row in Path("/proc").iterdir():
            if not row.name.isdigit():
                continue
            pid = int(row.name)
            try:
                if pid == self._proc.pid or os.getsid(pid) != self._proc.pid:
                    continue
                fd = os.pidfd_open(pid)
                try:
                    if os.getsid(pid) == self._proc.pid:
                        signal.pidfd_send_signal(fd, signal.SIGKILL)
                finally:
                    os.close(fd)
            except ProcessLookupError:
                pass

    def stop(self):
        with self._lock:
            if self._end is None:
                self._terminate_group()

    def wait(self):
        # Do not reap the leader before killing lingering workers. It reserves the
        # process group ID and prevents signalling a newly reused PID.
        os.waitid(os.P_PID, self._proc.pid, os.WEXITED | os.WNOWAIT)
        with self._lock:
            self._terminate_group()
            try:
                self._terminate_subgroups()
            finally:
                self._end = time.monotonic()
                status = self._proc.wait()
            return status

    def close(self):
        self._resources.close()

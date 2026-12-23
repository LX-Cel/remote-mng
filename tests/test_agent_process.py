"""The local Agent transport never needs account credentials or a real CLI."""
import asyncio
import json
import os
from pathlib import Path
import sys
import threading

import pytest

from remote_mng.agent_process import TerminalLineTooLong, spawn
from remote_mng.runtime import wait_process_exit


@pytest.fixture
def program(tmp_path):
    path = tmp_path / "codeagent 模拟工具.py"

    def script(source, *args):
        path.write_text(source, encoding="utf-8")
        return [sys.executable, "-u", str(path), *args]
    return script


def options(cwd, **kw):
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "PATH", "TEMP", "TMP") if k in os.environ}
    env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8", SELECTED="模板 1")
    return dict(cwd=cwd, env=env, interactive=False, on_output=lambda *_: None) | kw


async def test_codeagent_pipes_literal_argv_separate_channels_and_utf8(tmp_path, program, monkeypatch):
    monkeypatch.setenv("UNRELATED_MANAGER_VARIABLE", "absent")
    prompt = '"检查" $(touch file) ; & | *\n第二行\\'
    args = ["--prompt", prompt, "", "two words"]
    argv = program("""
import os, sys, json, time
assert not any(os.isatty(i) for i in range(3))
assert 'UNRELATED_MANAGER_VARIABLE' not in os.environ
sys.stderr.buffer.write('提示'.encode()[:1])
time.sleep(0.05)
sys.stderr.buffer.write('提示'.encode()[1:])
print(json.dumps([sys.argv[1:], sys.stdin.read(), os.getcwd(), os.environ['SELECTED']]))
sys.exit(7)
""", *args)
    loop_thread = threading.get_ident()
    channels = {"stdout": "", "stderr": ""}

    def receive(name, text):
        assert threading.get_ident() == loop_thread
        channels[name] += text

    process = await spawn(argv, **options(tmp_path, stdin=prompt, on_output=receive))
    try:
        assert await asyncio.wait_for(process.wait(), 12) == 7
        assert channels["stderr"] == "提示"
        argv, incoming, cwd, value = json.loads(channels["stdout"])
        assert (argv, incoming, Path(cwd), value) == (args, prompt, tmp_path, "模板 1")
        assert not (tmp_path / "file").exists()
        with pytest.raises(ValueError):
            await process.write("second input")
    finally:
        await process.close()


async def test_simultaneous_full_pipes_do_not_deadlock(tmp_path, program):
    argv = program("""
import sys
sys.stderr.buffer.write(b'e'*250000)
sys.stdout.buffer.write(b'o'*250000)
assert len(sys.stdin.buffer.read()) == 300000
""")
    lengths = {"stdout": 0, "stderr": 0}

    def receive(name, text):
        lengths[name] += len(text)

    process = await spawn(argv, **options(tmp_path, stdin="x"*300000, on_output=receive))
    try:
        assert await asyncio.wait_for(process.wait(), 12) == 0
        assert lengths == {"stdout": 250000, "stderr": 250000}
    finally:
        await process.close()


async def _until(check, outputs):
    try:
        async with asyncio.timeout(12):
            while not check():
                await asyncio.sleep(0.02)
    except TimeoutError:
        pytest.fail(f"Missing terminal reply. Received {''.join(outputs)[-300:]!r}")


async def test_codeagent_native_terminal_resize_multiple_turns(tmp_path, program):
    argv = program("""
import os, sys
assert all(os.isatty(fd) for fd in range(3))
if os.name != 'nt':
    assert os.tcgetpgrp(0) == os.getpgrp()
def size():
    return '%dx%d' % os.get_terminal_size()
print('READY-' + size())
for turn in range(2):
    msg = input()
    print('REPLY-%s-%s-%s' % (turn, msg, size()))
""")
    output = []

    def receive(name, text):
        assert name == "stdout"
        output.append(text)

    process = await spawn(argv, **options(tmp_path, interactive=True, cols=93, rows=33, on_output=receive))
    try:
        await _until(lambda: "READY-93x33" in "".join(output), output)
        with pytest.raises(ValueError):
            await process.resize(0, 9)
        await process.write("你好\r")
        await _until(lambda: "REPLY-0-你好-93x33" in "".join(output), output)
        await process.resize(70, 24)
        await process.write("done\r")
        assert await asyncio.wait_for(process.wait(), 12) == 0
        assert "REPLY-1-done-70x24" in "".join(output)
        with pytest.raises(BrokenPipeError):
            await process.write("cannot replay")
    finally:
        await process.close()


@pytest.mark.skipif(os.name != "posix", reason="Linux n_tty line discipline")
async def test_linux_canonical_terminal_refuses_truncation_without_partial_input(tmp_path, program):
    argv = program("""
import termios
attrs = termios.tcgetattr(0)
assert attrs[3] & termios.ICANON
attrs[3] &= ~termios.ECHO
termios.tcsetattr(0, termios.TCSANOW, attrs)
print('COOKED')
assert input() == 'prefix' + '界' * 1363
attrs[3] &= ~termios.ICANON
termios.tcsetattr(0, termios.TCSANOW, attrs)
print('RAW')
assert input() == '界' * 2300
""")
    output = []
    process = await spawn(argv, **options(tmp_path, interactive=True, on_output=lambda _, t: output.append(t)))
    try:
        await _until(lambda: "COOKED" in "".join(output), output)
        with pytest.raises(TerminalLineTooLong):
            await process.write("partial\r" + "界" * 1366 + "\r")
        await process.write("prefix")
        with pytest.raises(TerminalLineTooLong):
            await process.write("界" * 1363 + "x\r")
        await process.write("界" * 1363 + "\r")  # exactly 4095 UTF-8 bytes
        await _until(lambda: "RAW" in "".join(output), output)
        await process.write("界" * 2300 + "\r")
        assert await asyncio.wait_for(process.wait(), 10) == 0
    finally:
        await process.close()


@pytest.mark.parametrize("interactive", [False, True])
@pytest.mark.parametrize("cancel", [False, True])
async def test_tree_reaped_on_exit_or_concurrent_cancel(tmp_path, program, interactive, cancel):
    argv = program("""
import os, subprocess, sys, time
from pathlib import Path
group = {'process_group': 0} if os.name == 'posix' else {}
worker = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], **group)
Path('ids').write_text(str(worker.pid))
""" + ("time.sleep(120)" if cancel else "sys.exit(9)"))
    process = await spawn(argv, **options(tmp_path, interactive=interactive))
    try:
        pid_file = tmp_path / "ids"
        await _until(lambda: pid_file.exists() and pid_file.stat().st_size, [])
        if cancel:
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(process.wait(), .05)
            await asyncio.wait_for(asyncio.gather(process.close(), process.close()), 12)
            assert await process.wait() != 0
        else:
            assert await asyncio.wait_for(process.wait(), 12) == 9
        assert await wait_process_exit(int(pid_file.read_text()), timeout=4)
    finally:
        await process.close()


async def test_malformed_launch_rejected(tmp_path, program):
    opts = options(tmp_path)
    with pytest.raises(ValueError):
        await spawn(["codeagent"], **opts)
    with pytest.raises(ValueError):
        await spawn(program("pass", "\0"), **opts)
    with pytest.raises(ValueError):
        await spawn(program("pass"), **(opts | {"interactive": True, "stdin": "unexpected"}))
    if os.name == "nt":
        with pytest.raises(ValueError):
            await spawn([str(tmp_path / "agent.cmd")], **opts)
    with pytest.raises(OSError):
        await spawn([str(tmp_path / "missing.exe")], **opts)


@pytest.mark.parametrize("interactive", [False, True])
async def test_overflow_callback_terminates_and_drains_all_streams(tmp_path, program, interactive):
    calls = []

    def overflow(name, chunk):
        if "FLOOD" in chunk:
            calls.append(name)
            raise BufferError("transcript too large")

    process = await spawn(program("while True: print('FLOOD' * 50)"),
                          **options(tmp_path, on_output=overflow, interactive=interactive))
    try:
        with pytest.raises(BufferError, match="transcript too large"):
            await asyncio.wait_for(process.wait(), 10)
        assert calls == ["stdout"]
    finally:
        await process.close()


@pytest.mark.parametrize("interactive", [False, True])
async def test_repeated_cancellation_during_launch_does_not_leak_worker(tmp_path, program, monkeypatch, interactive):
    from remote_mng import agent_process

    starting = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    original = agent_process.Child

    def delayed(*args):
        child = original(*args)
        loop.call_soon_threadsafe(starting.set)
        release.wait(10)
        return child

    monkeypatch.setattr(agent_process, "Child", delayed)
    task = asyncio.create_task(spawn(program("""
import os, time
from pathlib import Path
Path('pid').write_text(str(os.getpid()))
time.sleep(120)
"""), **options(tmp_path, interactive=interactive)))
    try:
        await asyncio.wait_for(starting.wait(), 10)
        pid_file = tmp_path / "pid"
        await _until(lambda: pid_file.exists() and pid_file.stat().st_size, [])
    finally:
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()  # while waiting for the already-submitted launch to finish
        await asyncio.sleep(0)
        interrupted = task.done()
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 12)
    assert await wait_process_exit(int(pid_file.read_text()), timeout=4)
    assert not interrupted

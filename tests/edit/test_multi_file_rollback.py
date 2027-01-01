#!/usr/bin/env python3
"""Inject late exchange failures into an owned, synthetic Blood edit child.

Run: python3 -B tests/edit/test_multi_file_rollback.py ./term-llm
Requires Linux x86-64 with PTRACE_GET_SYSCALL_INFO and an exchange-capable
fixture filesystem. No production fault hooks or tracee memory/argument reads.
"""

import ctypes
import errno
import fcntl
import os
import platform
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import termios
import time
from contextlib import contextmanager
from pathlib import Path

from multi_file_edit_fixture import Fixture


NAMES = ("a.txt", "b.txt", "c.txt")
BEFORE = (b"alpha-before-a41\n", b"beta-before-a41\n", b"gamma-before-a41\n")
AFTER = (b"ALPHA-AFTER-A41\n", b"BETA-AFTER-A41\n", b"GAMMA-AFTER-A41\n")


def proposal(count):
    return "\n".join(
        f"[FILE: notes/{name}]\n<<<<<<< SEARCH\n"
        f"{old.decode()}=======\n{new.decode()}>>>>>>> REPLACE\n[/FILE]\n"
        for name, old, new in zip(NAMES[:count], BEFORE, AFTER)
    )


CSI = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]")

# Linux x86-64 ABI; the only two user-area words accessed are the syscall
# selector (orig_rax) and return value (rax), never syscall arguments.
PTRACE_TRACEME = 0
PTRACE_PEEKUSER = 3
PTRACE_POKEUSER = 6
PTRACE_SYSCALL = 24
PTRACE_SETOPTIONS = 0x4200
PTRACE_GET_SYSCALL_INFO = 0x420E
PTRACE_O_TRACESYSGOOD = 1
PTRACE_O_EXITKILL = 0x100000
SYSCALL_ENTRY, SYSCALL_EXIT = 1, 2
SYS_RENAMEAT2 = 316
RAX, ORIG_RAX = 10 * 8, 15 * 8


class ExchangeFaults:
    def __init__(self, count, fail_reverse, after_exchange):
        self.call = ctypes.CDLL(None, use_errno=True).ptrace
        self.call.argtypes = (ctypes.c_uint, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
        self.call.restype = ctypes.c_long
        self.failed = {count, count + 1} if fail_reverse else {count}
        self.after_exchange = after_exchange
        self.results = []
        self.active = False

    def ptrace(self, request, pid=0, addr=0, data=0):
        ctypes.set_errno(0)
        result = self.call(request, pid, ctypes.c_void_p(addr), ctypes.c_void_p(data))
        err = ctypes.get_errno()
        if result == -1 and err:
            raise OSError(err, f"ptrace({request:#x}): {os.strerror(err)}")
        return result

    def prepare_child(self):
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
        self.ptrace(PTRACE_TRACEME)

    def syscall_stop(self, pid):
        # Ask for only the one-byte entry/exit tag, not syscall info payload.
        op = ctypes.c_ubyte()
        self.ptrace(PTRACE_GET_SYSCALL_INFO, pid, 1, ctypes.addressof(op))
        index = len(self.results) + 1
        if op.value == SYSCALL_ENTRY:
            self.active = self.ptrace(PTRACE_PEEKUSER, pid, ORIG_RAX) == SYS_RENAMEAT2
            if self.active and index in self.failed:
                # Replace the selector with an invalid one so no rename occurs.
                self.ptrace(PTRACE_POKEUSER, pid, ORIG_RAX, -1)
        elif op.value == SYSCALL_EXIT and self.active:
            result = self.ptrace(PTRACE_PEEKUSER, pid, RAX)
            if index in self.failed:
                assert result == -errno.ENOSYS, (index, result)
                result = -errno.EIO
                self.ptrace(PTRACE_POKEUSER, pid, RAX, result)
            self.results.append(result)
            self.active = False
            self.after_exchange(index, result)
        else:
            assert op.value == SYSCALL_EXIT, ("unexpected syscall stop", op.value)


@contextmanager
def traced_pty(fx, faults, count):
    master, slave = pty.openpty()
    targets = [arg for name in NAMES[:count] for arg in ("-f", f"notes/{name}")]
    try:
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 60, 100, 0, 0))
            proc = subprocess.Popen(
                fx.argv("--diff-format=replace", *targets, "uppercase selected files"),
                cwd=fx.root, env=fx.env, stdin=slave, stdout=slave, stderr=slave,
                start_new_session=True, preexec_fn=faults.prepare_child,
            )
        finally:
            os.close(slave)
        try:
            yield proc, master
        finally:
            if proc.returncode is None:
                # Do not use Popen.poll()/wait(): a ptrace stop is not an exit.
                try:
                    os.kill(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                while True:
                    _, status = os.waitpid(proc.pid, 0)
                    if not os.WIFSTOPPED(status):
                        proc.returncode = os.waitstatus_to_exitcode(status)
                        break
    finally:
        os.close(master)


def read_pty(master, output, wait=0):
    if not select.select([master], [], [], wait)[0]:
        return False
    try:
        data = os.read(master, 65536)
    except OSError as exc:
        if exc.errno == errno.EIO:  # Linux PTY after the slave closes.
            return False
        raise
    output.extend(data)
    assert len(output) <= 256 * 1024, "unexpectedly large synthetic edit output"
    return bool(data)


def run_review(fx, faults, count, before_approval):
    output = bytearray()
    approved = False
    started = False
    deadline = time.monotonic() + 20
    with traced_pty(fx, faults, count) as (proc, master):
        while time.monotonic() < deadline:
            pid, status = os.waitpid(proc.pid, os.WNOHANG)
            if pid:
                if not os.WIFSTOPPED(status):
                    proc.returncode = os.waitstatus_to_exitcode(status)
                    while read_pty(master, output):
                        pass
                    break
                stop = os.WSTOPSIG(status)
                if not started:
                    assert stop == signal.SIGTRAP, ("expected exec trap", status)
                    faults.ptrace(PTRACE_SETOPTIONS, pid, 0,
                                  PTRACE_O_TRACESYSGOOD | PTRACE_O_EXITKILL)
                    started = True
                    stop = 0
                elif stop == (signal.SIGTRAP | 0x80):
                    faults.syscall_stop(pid)
                    stop = 0
                faults.ptrace(PTRACE_SYSCALL, pid, 0, stop)
            if read_pty(master, output, 0 if pid else .001) and not approved:
                visible = CSI.sub(b"", output).replace(b"\r", b"")
                if b"Apply? y/n" in visible:
                    for name, proposed in zip(NAMES[:count], AFTER):
                        assert b"notes/" + name.encode() in visible, visible
                        assert b"+" + proposed.rstrip() in visible, visible
                    assert not faults.results, faults.results
                    before_approval()
                    assert os.write(master, b"y") == 1
                    approved = True
        else:
            raise AssertionError(("traced PTY timed out", bytes(output[-1600:])))
    visible = CSI.sub(b"", output).replace(b"\r", b"").lower()
    assert approved, ("never saw complete review", proc.returncode, visible[-1600:])
    assert proc.returncode > 0, (proc.returncode, visible[-1600:])
    return visible


def file_state(path):
    info = path.stat()
    return info.st_dev, info.st_ino, path.read_bytes()


def check_rollback(exe, *, count, fail_reverse):
    names = NAMES[:count]
    files = {f"notes/{name}": old for name, old in zip(names, BEFORE)}
    with Fixture(exe, files, proposal(count)) as fx:
        parent = fx.root / "notes"
        paths = tuple(parent / name for name in names)

        def states():
            return tuple(file_state(path) for path in paths)

        originals = states()
        published = []

        def before_approval():
            assert len(fx.requests) == 1, len(fx.requests)
            assert states() == originals
            assert sorted(path.name for path in parent.iterdir()) == list(names)

        def after_exchange(index, result):
            current = states()
            if index < count:
                slot = index - 1
                edited = current[slot]
                assert result == 0 and edited[2] == AFTER[slot], (index, result, edited)
                assert edited[:2] != originals[slot][:2], edited
                published.append(edited)
                assert current == tuple(published) + originals[index:]
            elif index == count:
                assert result == -errno.EIO
                assert current == tuple(published) + originals[count - 1:]
            elif not fail_reverse:
                # Observe each successful rollback: the newest published file
                # must regain its exact original inode before the preceding one.
                remaining = 2 * count - 1 - index
                assert result == 0 and 0 <= remaining < count - 1
                assert current == tuple(published[:remaining]) + originals[remaining:]

        faults = ExchangeFaults(count, fail_reverse, after_exchange)
        output = run_review(fx, faults, count, before_approval)
        assert len(fx.requests) == 1, len(fx.requests)
        expected = [0] * (count - 1) + [-errno.EIO] + ([-errno.EIO] if fail_reverse else [0] * (count - 1))
        assert faults.results == expected, (faults.results, output[-1600:])
        assert len(published) == count - 1, published
        extra = sorted(set(parent.iterdir()) - set(paths))
        if fail_reverse:
            assert b"partial" in output and b"rollback incomplete" in output, output[-1600:]
            assert b"recovery files" in output, output[-1600:]
            assert states() == (published[0],) + originals[1:]
            assert len(extra) == 1, extra
            assert file_state(extra[0]) == originals[0], "original inode not retained for recovery"
        else:
            assert b"batch not applied" in output and b"partial" not in output, output[-1600:]
            assert states() == originals
            assert not extra, ("temps remain after complete rollback", extra)


def main():
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        raise SystemExit(f"Usage: python3 -B {sys.argv[0]} ./term-llm")
    if (sys.platform != "linux" or platform.machine() != "x86_64"
            or struct.calcsize("P") != 8):
        raise SystemExit("this regression requires the Linux x86-64 syscall ABI")
    exe = str(Path(sys.argv[1]).resolve(strict=True))
    check_rollback(exe, count=2, fail_reverse=False)
    check_rollback(exe, count=2, fail_reverse=True)
    check_rollback(exe, count=3, fail_reverse=False)
    print("OK: late exchange failure rolls back in reverse order; reverse failure retains recovery inode")


if __name__ == "__main__":
    main()

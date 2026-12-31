#!/usr/bin/env python3
"""Cancel `edit` mid-request and at review: python3 -B tests/test_n03_edit_cancel.py ./term-llm.

Both loopback transports are exercised with a stalled POST plus the fixture's
started barrier. PTY Ctrl+C and an external SIGINT must exit 130 without
touching the target, and Ctrl+C at the review prompt must also exit 130 with
the target bytes, inode, mtime, and directory entries unchanged. The PTY
helper retains the slave fd so termios can be checked after the child exits.
"""

import errno
import fcntl
import os
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import termios
import time
from pathlib import Path

from n03_edit_fixture import EditFixture


REQUEST = "Rewrite beta as BETA."
TARGET = "note.txt"
BEFORE = "alpha\nbeta\ngamma\n"
REPLY = (
    f"[FILE: {TARGET}]\n"
    "<<<<<<< SEARCH\n"
    "beta\n"
    "=======\n"
    "BETA\n"
    ">>>>>>> REPLACE\n"
    "[/FILE]\n"
)
TRANSPORTS = ("ollama", "chatgpt")
ANSI_CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def visible(raw):
    return ANSI_CSI.sub("", raw.decode("utf-8", "replace")).replace("\r", "")


class RetainedPty:
    """Run the CLI on a PTY while keeping the slave fd open in the test."""

    def __init__(self, exe, fixture, *args, rows=40, cols=110):
        self.master, self.slave = pty.openpty()
        self.before = termios.tcgetattr(self.slave)
        fcntl.ioctl(self.slave, termios.TIOCSWINSZ,
                    struct.pack("HHHH", rows, cols, 0, 0))
        self.raw = bytearray()
        self.offset = 0
        self.closed = False
        argv = [str(exe), "--config", str(fixture.config), *map(str, args)]
        env = {str(key): str(value) for key, value in fixture.env.items()}
        self.proc = subprocess.Popen(
            argv,
            cwd=str(fixture.root),
            env=env,
            stdin=self.slave,
            stdout=self.slave,
            stderr=self.slave,
            start_new_session=True,
        )

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _read_once(self, timeout):
        if not select.select([self.master], [], [], timeout)[0]:
            return False
        try:
            chunk = os.read(self.master, 65536)
        except OSError as exc:
            if exc.errno == errno.EIO:
                return False
            raise
        if not chunk:
            return False
        self.raw.extend(chunk)
        return True

    def drain(self):
        while self._read_once(0):
            pass

    @property
    def text(self):
        self.drain()
        return visible(bytes(self.raw))

    def expect(self, label, timeout=5):
        deadline = time.monotonic() + timeout
        while True:
            text = self.text
            index = text.find(label, self.offset)
            if index >= 0:
                self.offset = index + len(label)
                return
            left = deadline - time.monotonic()
            if left <= 0:
                raise AssertionError((label, text[-1200:]))
            self._read_once(min(left, 0.05))

    def send(self, data):
        os.write(self.master, data if isinstance(data, bytes) else data.encode())

    def finish(self, timeout=5):
        deadline = time.monotonic() + timeout
        while self.proc.poll() is None and time.monotonic() < deadline:
            self._read_once(min(0.05, max(0.0, deadline - time.monotonic())))
        self.drain()
        if self.proc.returncode is None:
            raise AssertionError(("edit process did not exit", self.text[-1200:]))
        return self.proc.returncode

    def restored(self):
        return termios.tcgetattr(self.slave) == self.before

    def close(self):
        if self.closed:
            return
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        for fd in (self.master, self.slave):
            try:
                os.close(fd)
            except OSError:
                pass
        self.closed = True


def write_target(root):
    target = Path(root) / TARGET
    target.write_bytes(BEFORE.encode("utf-8"))
    return target


def snapshot(target):
    info = target.lstat()
    return (
        target.read_bytes(),
        info.st_ino,
        info.st_mode,
        info.st_mtime_ns,
        tuple(sorted(path.name for path in target.parent.iterdir())),
    )


def assert_unchanged(target, expected, label):
    current = snapshot(target)
    assert current == expected, (
        label, "target/inode/directory changed",
        {"bytes": current[0], "ino": current[1], "mode": current[2],
         "mtime_ns": current[3], "entries": current[4]},
        {"bytes": expected[0], "ino": expected[1], "mode": expected[2],
         "mtime_ns": expected[3], "entries": expected[4]},
    )


def wait_for_post(fixture, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if fixture.started.is_set() and len(fixture.requests) == 1:
            break
        time.sleep(0.01)
    assert fixture.started.is_set(), ("POST never reached fixture", fixture.requests)
    assert len(fixture.requests) == 1, ("unexpected requests", fixture.requests)


def cancel_mid_post(exe, transport, action):
    label = (transport, action)
    with EditFixture(exe, transport=transport, mode="stall") as fixture:
        target = write_target(fixture.root)
        expected = snapshot(target)
        with RetainedPty(exe, fixture, "edit", REQUEST, "-f", TARGET) as session:
            wait_for_post(fixture)
            assert fixture.requests[0].get("stream") is True, (
                label, fixture.requests[0])
            if action == "key":
                session.send(b"\x03")
            else:
                os.kill(session.proc.pid, signal.SIGINT)
            code = session.finish(timeout=5)
            assert code == 130, (label, code, session.text[-1200:])
            assert session.restored(), (label, "termios not restored")
            assert "Apply?" not in session.text, (label, session.text[-1200:])
        assert len(fixture.requests) == 1, (label, fixture.requests)
        assert_unchanged(target, expected, label)


def cancel_review(exe, transport):
    label = (transport, "review")
    with EditFixture(exe, transport=transport, reply=REPLY) as fixture:
        target = write_target(fixture.root)
        expected = snapshot(target)
        with RetainedPty(exe, fixture, "edit", REQUEST, "-f", TARGET) as session:
            session.expect("Apply?", timeout=5)
            session.expect("y/n", timeout=5)
            shown = session.text
            assert "beta" in shown and "BETA" in shown, (label, shown[-1200:])
            assert len(fixture.requests) == 1, (label, fixture.requests)
            assert_unchanged(target, expected, label)
            session.send(b"\x03")
            code = session.finish(timeout=5)
            assert code == 130, (label, code, session.text[-1200:])
            assert session.restored(), (label, "termios not restored")
        assert len(fixture.requests) == 1, (label, fixture.requests)
        assert_unchanged(target, expected, label)


def main():
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm")
    exe = str(Path(sys.argv[1]).resolve(strict=True))
    for transport in TRANSPORTS:
        for action in ("key", "signal"):
            cancel_mid_post(exe, transport, action)
    for transport in TRANSPORTS:
        cancel_review(exe, transport)
    print("OK: edit cancellation exits 130 without changes and restores the terminal")


if __name__ == "__main__":
    main()

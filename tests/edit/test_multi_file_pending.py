#!/usr/bin/env python3
"""A key pressed during a pending two-file proposal is not approval."""

import sys
import threading
from pathlib import Path

from multi_file_edit_fixture import Fixture


FILES = {"a.txt": b"first original\n", "b.txt": b"second original\n"}
REPLY = (
    "[FILE: a.txt]\n"
    "<<<<<<< SEARCH\n"
    "first original\n"
    "=======\n"
    "FIRST REVISED\n"
    ">>>>>>> REPLACE\n"
    "[/FILE]\n\n"
    "[FILE: b.txt]\n"
    "<<<<<<< SEARCH\n"
    "second original\n"
    "=======\n"
    "SECOND REVISED\n"
    ">>>>>>> REPLACE\n"
    "[/FILE]\n"
)


def snapshot(root):
    state = {}
    for name in FILES:
        path = root / name
        info = path.lstat()
        state[name] = (path.read_bytes(), info.st_dev, info.st_ino,
                       info.st_mode, info.st_mtime_ns, info.st_ctime_ns)
    return state


def check(exe):
    release = threading.Event()
    with Fixture(exe, FILES, REPLY, reply_gate=release) as fixture:
        before = snapshot(fixture.root)
        with fixture.pty("--diff-format=replace", "-f", "a.txt", "-f", "b.txt",
                         "Revise both files.") as session:
            try:
                assert fixture.posted.wait(timeout=5), "provider POST never arrived"
                session.send(b"y")
            finally:
                # Release even if setup failed so the fixture can clean up.
                release.set()

            for marker in (b"--- a.txt", b"+++ a.txt", b"-first original",
                           b"+FIRST REVISED", b"--- b.txt", b"+++ b.txt",
                           b"-second original", b"+SECOND REVISED", b"Apply?"):
                session.expect(marker)
            assert snapshot(fixture.root) == before, "queued y changed a target at review"
            session.send(b"n")
            status, output = session.finish()
            assert status == 2, ("fresh n must decline", status, output[-2000:])

        assert len(fixture.requests) == 1, ("provider POST count", len(fixture.requests))
        assert snapshot(fixture.root) == before, "queued y changed a target despite decline"


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {sys.argv[0]} /path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
    print("OK: pending approval key cannot authorize either edit")

#!/usr/bin/env python3
"""Late external-change conflicts for the single-file edit command.

Run with: python3 -B tests/test_n03_edit_conflict.py ./term-llm

The real PTY review prompt is the barrier: each target is altered only after
the complete diff with "Apply? y/n" is visible. Accepting with a fresh y must
then fail as a conflict because the snapshot no longer matches, preserve the
external result (including its inode), and leave no temporary files behind.
"""

import os
import re
import stat
import sys
from pathlib import Path

from n03_edit_fixture import EditFixture


TARGET = "notes/conflict.txt"
REQUEST = "Rewrite beta as BETA."
BEFORE = b"alpha\nbeta\ngamma\n"
PROPOSED = b"alpha\nBETA\ngamma\n"
# Same byte length as the original so only contents/timestamps reveal it.
INPLACE = b"alpha\nZEUS\ngamma\n"
REPLY = (
    f"[FILE: {TARGET}]\n"
    "<<<<<<< SEARCH\n"
    "beta\n"
    "=======\n"
    "BETA\n"
    ">>>>>>> REPLACE\n"
    "[/FILE]\n"
)
ANSI_CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def text_of(output):
    if isinstance(output, bytes):
        output = output.decode("utf-8", "replace")
    return ANSI_CSI.sub("", output).replace("\r", "")


def prepare(fx):
    target = fx.root / TARGET
    target.parent.mkdir(parents=True)
    target.write_bytes(BEFORE)
    return target, target.parent


def signature(path):
    info = path.lstat()
    return (info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def wait_for_review(session, fx, target):
    """Wait until the readable diff and the Apply prompt are both on screen."""
    session.expect("beta", timeout=5)
    session.expect("BETA", timeout=5)
    session.expect("Apply? y/n", timeout=5)
    assert len(fx.requests) == 1, fx.requests
    assert target.read_bytes() == BEFORE, "target changed before approval"


def assert_conflict(code, output, target, directory, expected_bytes, expected_inode):
    text = text_of(output)
    lowered = text.lower()
    assert code == 1, (code, text[-1200:])
    assert "file changed" in lowered and "rerun edit" in lowered, text[-1200:]
    assert target.read_bytes() == expected_bytes, target.read_bytes()
    assert target.stat().st_ino == expected_inode, (
        target.stat().st_ino, expected_inode)
    entries = sorted(path.name for path in directory.iterdir())
    assert entries == [target.name], entries


def check_in_place_mutation(exe):
    assert len(INPLACE) == len(BEFORE) == len(PROPOSED)
    assert INPLACE != PROPOSED
    with EditFixture(exe, transport="ollama", reply=REPLY) as fx:
        target, directory = prepare(fx)
        inode = target.stat().st_ino
        with fx.pty("edit", REQUEST, "-f", TARGET, rows=40, cols=110) as session:
            wait_for_review(session, fx, target)
            # External same-length, same-inode rewrite after the diff is shown.
            with open(target, "r+b") as handle:
                handle.seek(0)
                handle.write(INPLACE)
                handle.flush()
                os.fsync(handle.fileno())
            assert target.read_bytes() == INPLACE
            assert target.stat().st_ino == inode
            assert target.stat().st_size == len(BEFORE)
            external = signature(target)
            session.send(b"y")
            code, output = session.finish(timeout=5)
        assert len(fx.requests) == 1, fx.requests
        assert_conflict(code, output, target, directory, INPLACE, inode)
        assert signature(target) == external, (signature(target), external)


def check_atomic_replacement(exe):
    with EditFixture(exe, transport="ollama", reply=REPLY) as fx:
        target, directory = prepare(fx)
        original_inode = target.stat().st_ino
        mode = stat.S_IMODE(target.stat().st_mode)
        # Keep the old inode reachable so we can also prove it was not edited.
        pinned = os.open(target, os.O_RDONLY)
        try:
            with fx.pty("edit", REQUEST, "-f", TARGET, rows=40, cols=110) as session:
                wait_for_review(session, fx, target)
                # Atomic replace with byte-identical original contents: only
                # identity/timestamps distinguish this from the snapshot.
                replacement = directory / ".external-replace"
                replacement.write_bytes(BEFORE)
                os.chmod(replacement, mode)
                os.replace(replacement, target)
                replacement_inode = target.stat().st_ino
                assert replacement_inode != original_inode
                assert os.fstat(pinned).st_ino == original_inode
                assert target.read_bytes() == BEFORE
                assert sorted(path.name for path in directory.iterdir()) == [target.name]
                external = signature(target)
                session.send(b"y")
                code, output = session.finish(timeout=5)
            assert len(fx.requests) == 1, fx.requests
            assert_conflict(code, output, target, directory, BEFORE, replacement_inode)
            assert signature(target) == external, (signature(target), external)
            assert os.pread(pinned, len(BEFORE) + 1, 0) == BEFORE, "old inode mutated"
        finally:
            os.close(pinned)


def main():
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        raise SystemExit(f"Usage: python3 -B {sys.argv[0]} ./term-llm")
    exe = str(Path(sys.argv[1]).resolve(strict=True))
    check_in_place_mutation(exe)
    check_atomic_replacement(exe)
    print(
        "OK: late in-place and inode-replacement edits conflict, preserve the "
        "external result, and leave no temporary files"
    )


if __name__ == "__main__":
    main()

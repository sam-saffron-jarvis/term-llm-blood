#!/usr/bin/env python3
"""Blood A41: approve a subset, skip a no-op, and reject an unselected destination.

Run with: python3 -B tests/edit/test_multi_file_subset.py /absolute/path/to/blood-cli
"""

import sys
from pathlib import Path

from multi_file_edit_fixture import Fixture


SELECTED = ("a.txt", "b.txt")
UNSELECTED = "third.txt"
FILES = {"a.txt": b"alpha\n", "b.txt": b"beta\n", UNSELECTED: b"sentinel\n"}
ARGS = ("--diff-format=replace", "-f", "a.txt", "-f", "b.txt", "Review selected edits")
APPLY = b"Apply? y/n (Esc declines)"


def block(label, *pairs):
    body = "".join(
        f"<<<<<<< SEARCH\n{before}\n=======\n{after}\n>>>>>>> REPLACE\n"
        for before, after in pairs
    )
    return f"[FILE: {label}]\n{body}[/FILE]\n"


def file_state(path):
    info = path.lstat()
    # Snapshot reads may touch atime; inode, bytes, and write metadata must stay put.
    return (path.read_bytes(), info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def workspace_state(root):
    return (
        {name: file_state(root / name) for name in FILES},
        {path.name for path in root.iterdir()},
    )


def check_approve_subset(exe, changed, omitted):
    old = FILES[changed].decode().rstrip("\n")
    new = old.upper()
    with Fixture(exe, FILES, block(changed, (old, new))) as fixture:
        before = workspace_state(fixture.root)
        with fixture.pty(*ARGS) as session:
            for needle in (f"--- {changed}", f"+++ {changed}", f"-{old}", f"+{new}"):
                session.expect(needle.encode())
            session.expect(APPLY)
            assert workspace_state(fixture.root) == before, "files changed before approval"
            session.send(b"y")
            status, output = session.finish()
        assert status == 0, (changed, status, output[-1000:])
        assert f"+++ {omitted}".encode() not in output, output[-1000:]
        assert len(fixture.requests) == 1, len(fixture.requests)
        before_files, before_entries = before
        after_files, after_entries = workspace_state(fixture.root)
        assert after_entries == before_entries, "unexpected destination or leftover temporary file"
        assert after_files[changed][0] == f"{new}\n".encode(), after_files[changed]
        assert after_files[omitted] == before_files[omitted], "omitted file changed or was replaced"
        assert after_files[UNSELECTED] == before_files[UNSELECTED], "unselected file changed"


def check_empty_replacement(exe):
    reply = "[FILE: b.txt]\n<<<<<<< SEARCH\nbeta\n=======\n>>>>>>> REPLACE\n[/FILE]\n"
    with Fixture(exe, FILES, reply) as fixture:
        before_files, before_entries = workspace_state(fixture.root)
        with fixture.pty(*ARGS) as session:
            session.expect(b"+++ b.txt")
            session.expect(b"-beta")
            session.expect(APPLY)
            assert workspace_state(fixture.root) == (before_files, before_entries)
            session.send(b"y")
            status, output = session.finish()
        assert status == 0 and b"+++ a.txt" not in output, (status, output[-1000:])
        assert len(fixture.requests) == 1, fixture.requests
        after_files, after_entries = workspace_state(fixture.root)
        assert after_entries == before_entries
        assert after_files["b.txt"][0] == b"", "empty replacement was not applied"
        assert after_files["a.txt"] == before_files["a.txt"]
        assert after_files[UNSELECTED] == before_files[UNSELECTED]


def check_whole_plan_noop(exe):
    # One identical replacement and one cancelling sequence exercise replay,
    # rather than merely testing an empty provider response.
    reply = block("a.txt", ("alpha", "alpha")) + "\n" + block(
        "b.txt", ("beta", "intermediate"), ("intermediate", "beta"),
    )
    with Fixture(exe, FILES, reply) as fixture:
        before = workspace_state(fixture.root)
        with fixture.pty(*ARGS) as session:
            status, output = session.finish()
        assert status == 3 and b"No edits proposed" in output, (status, output[-1000:])
        assert b"Apply?" not in output, output[-1000:]
        assert len(fixture.requests) == 1, len(fixture.requests)
        assert workspace_state(fixture.root) == before, "no-op changed the workspace"


def check_unselected_destination(exe):
    # A valid selected block cannot make a later model-controlled label writable.
    reply = block("a.txt", ("alpha", "ALPHA")) + "\n" + block(
        UNSELECTED, ("sentinel", "overwrite"),
    )
    with Fixture(exe, FILES, reply) as fixture:
        before = workspace_state(fixture.root)
        with fixture.pty(*ARGS) as session:
            status, output = session.finish()
        assert status == 1, (status, output[-1000:])
        assert b"Apply?" not in output and b"+++ a.txt" not in output, output[-1000:]
        assert len(fixture.requests) == 1, len(fixture.requests)
        assert workspace_state(fixture.root) == before, "unselected proposal changed the workspace"


def main():
    if len(sys.argv) != 2:
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/blood-cli")
    exe = Path(sys.argv[1]).resolve()
    check_approve_subset(exe, *SELECTED)
    check_approve_subset(exe, *reversed(SELECTED))
    check_empty_replacement(exe)
    check_whole_plan_noop(exe)
    check_unselected_destination(exe)


if __name__ == "__main__":
    main()

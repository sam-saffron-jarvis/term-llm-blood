#!/usr/bin/env python3
"""Exercise the coordinated edit reply grammar through the Blood CLI."""

import sys
from pathlib import Path

from multi_file_edit_fixture import Fixture


ARGS = ("--diff-format=replace", "-f", "a.txt", "-f", "b.txt", "Update both files")
FILES = {"a.txt": b"alpha\nomega\n", "b.txt": b"beta\n", "foreign.txt": b"beta\n"}
FIRST_CHANGE = "A41_FIRST_VALID_CHANGE"


def block(label, search, replacement):
    return (f"[FILE: {label}]\n<<<<<<< SEARCH\n{search}\n=======\n"
            f"{replacement}\n>>>>>>> REPLACE\n[/FILE]\n")


def bad_replies():
    first = block("a.txt", "alpha", FIRST_CHANGE)
    second = block("b.txt", "beta", "BETA")
    tails = {
        "foreign-label": block("foreign.txt", "beta", "FOREIGN"),
        # Both duplicate blocks replay independently, or even in sequence.
        "duplicate-label": block("a.txt", "omega", "A41_DUPLICATE_CHANGE"),
        "missing-final-file-close": second.removesuffix("[/FILE]\n"),
        "trailing-text": "This is not an ABOUT block.\n",
        "text-after-about": second + "[ABOUT]\nComplete.\n[/ABOUT]\nStray text.\n",
        "mixed-formats": "--- b.txt\n+++ b.txt\n@@ -1 +1 @@\n-beta\n+BETA\n",
        "unmatched-second-search": block("b.txt", "not the snapshot", "BETA"),
    }
    return {name: first + "\n" + tail for name, tail in tails.items()}


def file_state(root, files):
    state = {}
    for name in files:
        path = root / name
        st = path.stat()
        state[name] = (path.read_bytes(), st.st_dev, st.st_ino, st.st_mode,
                       st.st_nlink, st.st_mtime_ns, st.st_ctime_ns)
    return state


def check_rejection(exe, name, reply, *, interactive):
    case = (name, "pty" if interactive else "dry-run")
    with Fixture(exe, FILES, reply) as fixture:
        before = file_state(fixture.root, FILES)
        if interactive:
            # Never send a key; unexpected review is a failure, not a decision.
            with fixture.pty(*ARGS) as session:
                status, output = session.finish()
        else:
            result = fixture.run("--dry-run", *ARGS)
            status = result.returncode
            assert result.stdout == b"", (case, result.stdout)
            assert result.stderr.strip(), (case, "missing diagnostic")
            output = result.stderr

        assert status == 1, (case, status, output)
        assert len(fixture.requests) == 1, (case, len(fixture.requests))
        assert b"term-llm:" in output, (case, "missing diagnostic", output)
        for marker in (b"--- a.txt", FIRST_CHANGE.encode(), b"Proposed edit", b"Apply?", b"y/n"):
            assert marker not in output, (case, marker, output)
        assert file_state(fixture.root, FILES) == before, (case, "file changed")


def check_marker_like_payload(exe):
    # Both bracket-like text inside a line and a marker prefix with trailing
    # literal text are data. Only the actual b.txt block may open that target.
    old = "old [FILE: b.txt]\n[FILE: foreign.txt] is literal"
    new = "new [FILE: b.txt]\n[FILE: a.txt] is literal"
    files = {"a.txt": (old + "\n").encode(), "b.txt": b"beta\n"}
    reply = (block("b.txt", "beta", "BETA") + "\n" + block("a.txt", old, new)
             + "\n[ABOUT]\nBoth files updated.\n[/ABOUT]\n")
    with Fixture(exe, files, reply) as fixture:
        before = file_state(fixture.root, files)
        result = fixture.run("--dry-run", *ARGS)
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert len(fixture.requests) == 1, len(fixture.requests)
        out = result.stdout
        assert 0 <= out.find(b"--- a.txt\n") < out.find(b"--- b.txt\n"), out
        for line in (b"-old [FILE: b.txt]", b"-[FILE: foreign.txt] is literal",
                     b"+new [FILE: b.txt]", b"+[FILE: a.txt] is literal", b"+BETA"):
            assert line + b"\n" in out, (line, out)
        assert b"Apply?" not in out + result.stderr, (out, result.stderr)
        assert file_state(fixture.root, files) == before, "preview changed files"


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: test_multi_file_protocol.py EXE")
    exe = Path(sys.argv[1]).resolve(strict=True)
    check_marker_like_payload(exe)
    for name, reply in bad_replies().items():
        for interactive in (False, True):
            check_rejection(exe, name, reply, interactive=interactive)
    print("OK: coordinated edits parse payload markers without previewing any rejected batch")


if __name__ == "__main__":
    main()

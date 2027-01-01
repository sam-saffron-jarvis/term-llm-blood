#!/usr/bin/env python3
"""Preview repeated literal targets in argv order, not model reply order.

Run with python3 -B tests/edit/test_multi_file_order.py EXE.
"""

import sys
from pathlib import Path

from multi_file_edit_fixture import Fixture


FILES = {"z,notes.txt": b"old comma target\n", "a.txt": b"old plain target\n"}
REPLY = """[FILE: a.txt]
<<<<<<< SEARCH
old plain target
=======
new plain target
>>>>>>> REPLACE
[/FILE]

[FILE: z,notes.txt]
<<<<<<< SEARCH
old comma target
=======
new comma target
>>>>>>> REPLACE
[/FILE]
"""
EXPECTED = (b"--- z,notes.txt\n+++ z,notes.txt\n@@ -1 +1 @@\n"
            b"-old comma target\n+new comma target\n"
            b"--- a.txt\n+++ a.txt\n@@ -1 +1 @@\n"
            b"-old plain target\n+new plain target\n")


def check_preview(exe, file_flags):
    with Fixture(exe, FILES, REPLY) as fixture:
        result = fixture.run("--dry-run", "--diff-format=replace", *file_flags,
                             "Update both target lines")
        assert result.returncode == 0, (file_flags, result)
        assert len(fixture.requests) == 1, (file_flags, len(fixture.requests))
        # Exact sections check that each pair of lines belongs to its own label,
        # and that neither reverse wire order nor alphabetical order wins.
        assert result.stdout == EXPECTED, (file_flags, result.stdout)
        actual = {name: (fixture.root / name).read_bytes() for name in FILES}
        assert actual == FILES, (file_flags, actual)


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: test_multi_file_order.py EXE")
    exe = Path(sys.argv[1]).resolve(strict=True)
    for file_flags in (("-f", "z,notes.txt", "--file=a.txt"),
                       ("--file", "z,notes.txt", "-fa.txt")):
        check_preview(exe, file_flags)
    print("OK: coordinated preview follows argv for mixed literal file flags")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""A replay failure on the second ranged target must suppress the whole batch."""

import sys
from pathlib import Path

from multi_file_edit_fixture import Fixture


BEFORE = {
    "a.txt": b"first prefix\nfirst original\nfirst tail\n",
    "b.txt": b"second prefix\nsecond original\nkeep this\nkeep that\n",
}
REPLY = """[FILE: a.txt]
<<<<<<< SEARCH
first original
=======
FIRST REPLAY CHANGE
>>>>>>> REPLACE
[/FILE]

[FILE: b.txt]
<<<<<<< SEARCH
second original
=======
SECOND REPLAY CHANGE
>>>>>>> REPLACE
[/FILE]
"""
PROMPT = b"Apply? y/n"
FIRST_PATCH = b"+++ a.txt"
SECOND_PATCH = b"+++ b.txt"
FIRST_CHANGE = b"FIRST REPLAY CHANGE"
SECOND_CHANGE = b"SECOND REPLAY CHANGE"


def args(second_range):
    return (
        "--diff-format=replace", "-f", "a.txt:1-3", "-f", f"b.txt:{second_range}",
        "Change the two selected original lines.",
    )


def state(root):
    targets = {}
    for name in BEFORE:
        path = root / name
        st = path.stat()
        targets[name] = (path.read_bytes(), st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns)
    return targets, sorted(root.iterdir())


def check_rejected(exe, interactive):
    with Fixture(exe, BEFORE, REPLY) as fx:
        old = state(fx.root)
        # b's only exact match is on line 2. It would be found if replay used
        # the whole file, or accidentally reused a's range instead of b's.
        if interactive:
            with fx.pty(*args("3-4"), rows=60, cols=100) as cli:
                status, output = cli.finish()
        else:
            result = fx.run(*args("3-4"), "--dry-run")
            assert result.stdout == b"", result.stdout
            status, output = result.returncode, result.stderr

        assert status == 1, (status, output)
        assert b"SEARCH was not found" in output, output
        for unexpected in (FIRST_PATCH, SECOND_PATCH, FIRST_CHANGE, SECOND_CHANGE, PROMPT):
            assert unexpected not in output, (unexpected, output)
        assert len(fx.requests) == 1, len(fx.requests)
        assert state(fx.root) == old, "failed replay modified a target or left an extra file"


def check_in_range(exe):
    # Same files and complete reply, with only b's range changed to include line 2.
    with Fixture(exe, BEFORE, REPLY) as fx:
        old = state(fx.root)
        result = fx.run(*args("1-2"), "--dry-run")
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        rest = result.stdout
        for expected in (FIRST_PATCH, b"+" + FIRST_CHANGE, SECOND_PATCH, b"+" + SECOND_CHANGE):
            _, found, rest = rest.partition(expected)
            assert found, (expected, result.stdout)
        assert PROMPT not in result.stdout + result.stderr
        assert len(fx.requests) == 1, len(fx.requests)
        assert state(fx.root) == old, "dry-run modified a target or left an extra file"


def main():
    exe = Path(sys.argv[1]).resolve(strict=True)
    check_rejected(exe, interactive=False)
    check_rejected(exe, interactive=True)
    check_in_range(exe)
    print("OK: second target's range gates the entire replay before preview or approval")


if __name__ == "__main__":
    main()

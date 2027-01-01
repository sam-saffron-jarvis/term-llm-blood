#!/usr/bin/env python3
"""A stale target invalidates the whole approved batch, even if omitted."""

import os
import sys
from pathlib import Path

from multi_file_edit_fixture import Fixture


FIRST = "notes/first.txt"
SECOND = "notes/second.txt"
ORIGINALS = {FIRST: b"old alpha\n", SECOND: b"old bravo\n"}
EXTERNAL = b"new bravo\n"  # Same length as the original, but not the approved edit.


def block(target, old, new):
    return f"[FILE: {target}]\n<<<<<<< SEARCH\n{old}\n=======\n{new}\n>>>>>>> REPLACE\n[/FILE]\n"


def version(path):
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def check_stale(exe, *, omitted):
    case = "omitted target" if omitted else "edited target"
    reply = block(FIRST, "old alpha", "fixed alpha")
    if not omitted:
        reply += "\n" + block(SECOND, "old bravo", "fixed bravo")
    with Fixture(exe, ORIGINALS, reply) as fx:
        first = fx.root / FIRST
        second = fx.root / SECOND
        original_versions = {path: version(path) for path in (first, second)}
        expected_entries = {first.name, second.name}
        with fx.pty("--diff-format=replace", "-f", FIRST, "-f", SECOND, "Revise the notes.") as review:
            review.expect(b"fixed alpha")
            if not omitted:
                review.expect(b"fixed bravo")
            review.expect(b"Apply? y/n")
            for target, contents in ORIGINALS.items():
                path = fx.root / target
                assert path.read_bytes() == contents, (case, target, "changed before approval")
                assert version(path) == original_versions[path], (case, target, "replaced before approval")
            assert {path.name for path in first.parent.iterdir()} == expected_entries, case

            # Replace the second target only after the complete review is visible.
            # First is always staged, and precedes second in argv. It must stay original.
            replacement = second.with_name("external-replacement")
            replacement.write_bytes(EXTERNAL)
            os.replace(replacement, second)
            external_version = version(second)
            assert external_version[:2] != original_versions[second][:2], case
            review.send(b"y")
            status, output = review.finish()

        assert len(fx.requests) == 1, (case, len(fx.requests))
        assert status == 1, (case, status, output[-1500:])
        assert b"file changed" in output.lower() and b"rerun edit" in output.lower(), (case, output[-1500:])
        assert first.read_bytes() == ORIGINALS[FIRST], (case, "unaffected sibling was edited")
        assert version(first) == original_versions[first], (case, "unaffected sibling was replaced")
        assert second.read_bytes() == EXTERNAL, (case, "external contents were overwritten")
        assert version(second) == external_version, (case, "external replacement was modified")
        entries = {path.name for path in first.parent.iterdir()}
        assert entries == expected_entries, (case, entries)


def main():
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        raise SystemExit(f"Usage: python3 -B {sys.argv[0]} ./term-llm")
    exe = str(Path(sys.argv[1]).resolve(strict=True))
    check_stale(exe, omitted=False)
    check_stale(exe, omitted=True)
    print("OK: stale edited and omitted targets both block the approved batch")


if __name__ == "__main__":
    main()

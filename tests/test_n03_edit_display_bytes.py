#!/usr/bin/env python3
"""Preview display bytes for the single-file edit flow.

Run with: python3 -B tests/test_n03_edit_display_bytes.py ./term-llm

A real provider reply proposes bytes containing carriage return, ESC, a
right-to-left override and a whitespace-only change on a file with no final
newline. Non-TTY and --dry-run previews must show the exact escaped old and
new bytes (so whitespace and the missing final newline stay visible), remain
free of raw terminal controls and provider ABOUT text, and leave the target
file untouched.
"""

import re
import sys
from pathlib import Path

from n03_edit_fixture import EditFixture


TARGET = "target.txt"

# Old file bytes: no NUL, valid UTF-8, no final newline.
BEFORE = (
    b"alpha keep\n"
    b"cr\rline old\n"
    b"esc\x1b[31m red\n"
    b"bidi\xe2\x80\xae old\n"
    b"  ws  two\tspaces\n"
    b"tail line"
)

ABOUT_MARKER = b"ABOUT-HIDDEN-n03-7c1f"
ABOUT_SUMMARY = b"HIDDEN-SUMMARY-n03-4e2a"

REPLY = (
    "[FILE: target.txt]\n"
    "<<<<<<< SEARCH\n"
    "cr\rline old\n"
    "=======\n"
    "cr\rline new\n"
    ">>>>>>> REPLACE\n"
    "<<<<<<< SEARCH\n"
    "esc\x1b[31m red\n"
    "=======\n"
    "esc\x1b[32m green\n"
    ">>>>>>> REPLACE\n"
    "<<<<<<< SEARCH\n"
    "bidi\u202e old\n"
    "=======\n"
    "bidi\u202e new\n"
    ">>>>>>> REPLACE\n"
    "<<<<<<< SEARCH\n"
    "  ws  two\tspaces\n"
    "=======\n"
    "  ws two  spaces\n"
    ">>>>>>> REPLACE\n"
    "<<<<<<< SEARCH\n"
    "tail line\n"
    "=======\n"
    "tail changed\n"
    ">>>>>>> REPLACE\n"
    "[/FILE]\n"
    "[ABOUT]\n"
    "ABOUT-HIDDEN-n03-7c1f HIDDEN-SUMMARY-n03-4e2a\n"
    "[/ABOUT]\n"
)

# Escaped content expected for each changed payload (contract: lossless
# ASCII escaping with backslash escapes and uppercase hex digits).
ESCAPED_PAIRS = (
    (b"cr\\x0Dline old", b"cr\\x0Dline new", "carriage return"),
    (b"esc\\x1B[31m red", b"esc\\x1B[32m green", "ESC"),
    (b"bidi\\xE2\\x80\\xAE old", b"bidi\\xE2\\x80\\xAE new", "bidi"),
    (b"  ws  two\\x09spaces", b"  ws two  spaces", "whitespace"),
)


def to_bytes(value):
    if value is None:
        return b""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    return value.encode("utf-8", "surrogateescape")


def unpack(result):
    """Accept CompletedProcess-like results (and simple tuples) from run()."""
    if hasattr(result, "returncode"):
        return (result.returncode, to_bytes(getattr(result, "stdout", b"")),
                to_bytes(getattr(result, "stderr", b"")))
    if hasattr(result, "code"):
        return (result.code, to_bytes(getattr(result, "stdout", b"")),
                to_bytes(getattr(result, "stderr", b"")))
    if isinstance(result, tuple):
        if len(result) == 2:
            return result[0], to_bytes(result[1]), b""
        if len(result) >= 3:
            return result[0], to_bytes(result[1]), to_bytes(result[2])
    raise AssertionError(("unexpected run() result", type(result), result))


def lines_with(data, needle):
    return [line for line in data.split(b"\n") if needle in line]


def check_preview(label, out, err):
    assert out, (label, "preview produced no stdout")

    # Preview output is plaintext: only printable ASCII and LF. No ESC, CR,
    # tab, DEL, C1 or non-ASCII/bidi bytes may reach the terminal.
    bad = sorted({b for b in out if (b < 0x20 and b != 0x0A) or b >= 0x7F})
    assert not bad, (label, "raw control or non-ASCII byte in stdout", bad, out[:700])
    assert b"\r" not in out and b"\x1b" not in out, (label, out[:700])
    assert b"\xe2\x80\xae" not in out, (label, "raw bidi bytes in stdout")
    assert b"\t" not in out, (label, "raw tab in stdout")
    # No double escaping of the backslash/X sequences (would not be lossless).
    assert b"\\\\" not in out, (label, "double-escaped backslashes", out[:700])

    # Every changed line appears exactly once as an escaped removal and once
    # as an escaped addition, with its diff marker, retaining all bytes.
    for old, new, what in ESCAPED_PAIRS:
        removed = lines_with(out, old)
        added = lines_with(out, new)
        assert len(removed) == 1, (label, what, "removal lines", removed, out[:900])
        assert len(added) == 1, (label, what, "addition lines", added, out[:900])
        assert b"-" in removed[0], (label, what, "missing removal marker", removed[0])
        assert b"+" in added[0], (label, what, "missing addition marker", added[0])

    assert b"alpha keep" in out, (label, "unchanged context missing", out[:900])

    assert re.search(
        rb"(no newline|no final|no-final|\beof\b)", out, re.IGNORECASE
    ), (label, "missing no-final-newline indicator", out[:900])

    # Provider ABOUT text is parsed and discarded, never displayed.
    for hidden in (ABOUT_MARKER, ABOUT_SUMMARY):
        assert hidden not in out, (label, "provider ABOUT leaked to stdout", hidden, out[:900])
        assert hidden not in err, (label, "provider ABOUT leaked to stderr", hidden, err[:600])
    assert b"Apply?" not in out and b"Apply?" not in err, (label, "preview prompted")

    # Stderr diagnostics must not carry raw terminal controls either.
    for raw in (b"\x1b", b"\r", b"\x07", b"\x00", b"\xe2\x80\xae"):
        assert raw not in err, (label, "terminal control in stderr", raw, err[:600])


def main():
    binary = str(Path(sys.argv[1]).resolve())
    for label, extra in (("dry-run", ("--dry-run",)), ("non-tty", ())):
        with EditFixture(binary, transport="ollama", reply=REPLY) as fx:
            target = fx.root / TARGET
            target.write_bytes(BEFORE)
            before_stat = target.stat()

            result = fx.run("edit", "replace the marked lines", "-f", TARGET, *extra)
            code, out, err = unpack(result)
            assert code == 0, (label, "preview exit", code, out[-800:], err[-500:])
            assert len(fx.requests) == 1, (label, "provider requests", len(fx.requests))

            check_preview(label, out, err)

            assert target.read_bytes() == BEFORE, (label, "preview modified target bytes")
            after_stat = target.stat()
            assert (
                after_stat.st_ino,
                after_stat.st_mode,
                after_stat.st_size,
                after_stat.st_mtime_ns,
            ) == (
                before_stat.st_ino,
                before_stat.st_mode,
                before_stat.st_size,
                before_stat.st_mtime_ns,
            ), (label, "preview changed target identity or metadata")


if __name__ == "__main__":
    main()
    print("OK: preview escapes control/bidi bytes losslessly, shows whitespace/EOF and hides ABOUT")

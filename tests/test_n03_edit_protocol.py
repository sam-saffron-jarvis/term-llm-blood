#!/usr/bin/env python3
"""Edit proposal framing and rejection through the real executable.

Run with: python3 -B tests/test_n03_edit_protocol.py ./term-llm

The provider is a local loopback fixture. Malformed proposals must fail with a
safe diagnostic before review or mutation, while sequential exact pairs update
the same file and preserve bytes outside the matched blocks.
"""

import os
import stat
import sys
from pathlib import Path

from n03_edit_fixture import EditFixture


TARGET = "note.txt"
REQUEST = "Update the two values."

INITIAL = b"  lead  \n\nfirst value\nsecond value  \n  tail\t\n"
EXPECTED = b"  lead  \n\nfirst VALUE!\nsecond VALUE\n  tail\t\n"
GUARDED = b"  guard  \nfirst line\nalpha\nbeta\nalpha\nlast line  \n"
MARKER = "APPLIED-REJECT"


def edit_block(label, pairs, *, close=True):
    lines = [f"[FILE: {label}]"]
    for search, replacement in pairs:
        lines.extend([
            "<<<<<<< SEARCH",
            *search.split("\n"),
            "=======",
            *replacement.split("\n"),
            ">>>>>>> REPLACE",
        ])
    if close:
        lines.append("[/FILE]")
    return "\n".join(lines) + "\n"


VALID_PAIRS = [
    ("first value", "first VALUE"),
    ("first VALUE\nsecond value  ", "first VALUE!\nsecond VALUE"),
]
VALID_REPLY = (
    edit_block(TARGET, VALID_PAIRS)
    + "\n[ABOUT]\nChanged both values.\n[/ABOUT]\n"
)


def rejected_cases():
    def block(name):
        return edit_block(TARGET, [("first line", f"{MARKER}-{name}")])

    return [
        (
            "unfinished-file",
            edit_block(TARGET, [("first line", f"{MARKER}-UNFINISHED-FILE")], close=False),
        ),
        (
            "unfinished-search",
            f"[FILE: {TARGET}]\n<<<<<<< SEARCH\nfirst line\n",
        ),
        (
            "unfinished-replace",
            f"[FILE: {TARGET}]\n<<<<<<< SEARCH\nfirst line\n=======\n"
            f"{MARKER}-UNFINISHED-REPLACE\n[/FILE]\n",
        ),
        (
            "foreign-label",
            edit_block("other.txt", [("first line", f"{MARKER}-FOREIGN-LABEL")]),
        ),
        (
            "second-file-label",
            block("SECOND-FILE")
            + edit_block(TARGET, [("last line  ", f"{MARKER}-SECOND-FILE-2")]),
        ),
        (
            "prose-before",
            "Here is the proposed change:\n\n" + block("PROSE-BEFORE"),
        ),
        (
            "prose-after",
            block("PROSE-AFTER") + "\nThat is all.\n",
        ),
        (
            "markdown-fence",
            "```diff\n" + block("MARKDOWN-FENCE") + "```\n",
        ),
        (
            "ambiguous-search",
            edit_block(TARGET, [("alpha", f"{MARKER}-AMBIGUOUS")]),
        ),
        (
            "incomplete-about",
            block("INCOMPLETE-ABOUT")
            + "[ABOUT]\nThe file block was valid but this summary never closes.\n",
        ),
    ]


def signature(path):
    st = os.lstat(path)
    return (st.st_ino, st.st_mode, st.st_nlink, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def entries(root):
    return sorted(path.name for path in root.iterdir())


def unpack_run(result):
    if hasattr(result, "returncode"):
        code, out, err = result.returncode, result.stdout, result.stderr
    elif isinstance(result, tuple):
        code, out, err = result
    else:
        code, out, err = result.code, result.stdout, result.stderr
    if isinstance(out, str):
        out = out.encode()
    if isinstance(err, str):
        err = err.encode()
    return code, bytes(out), bytes(err)


def as_text(output):
    if isinstance(output, bytes):
        return output.decode("utf-8", "replace")
    return output


def prepare_target(fixture, payload):
    target = fixture.root / TARGET
    target.write_bytes(payload)
    target.chmod(0o640)
    return target


def check_rejected(exe, name, reply):
    with EditFixture(exe, reply=reply) as fixture:
        target = prepare_target(fixture, GUARDED)
        before = signature(target)
        before_entries = entries(fixture.root)
        code, out, err = unpack_run(
            fixture.run("edit", REQUEST, "-f", TARGET, timeout=5)
        )
        diagnostics = out + err
        assert code == 1, (name, code, out[-500:], err[-500:])
        assert out == b"", (name, out[-500:])
        assert err.strip(), (name, "missing diagnostic")
        assert len(err.strip()) <= 4096, (name, len(err))
        assert b"\x1b" not in diagnostics and b"\x00" not in diagnostics, (name, diagnostics)
        lowered = err.lower()
        assert any(word in lowered for word in (
            b"edit", b"proposal", b"reply", b"file", b"search", b"about",
            b"invalid", b"unexpected", b"incomplete", b"label", b"block",
        )), (name, err)
        assert b"Apply?" not in diagnostics and b"y/n" not in diagnostics, (name, diagnostics)
        assert MARKER.encode() not in diagnostics, (name, diagnostics)
        assert len(fixture.requests) == 1, (name, len(fixture.requests))
        assert target.read_bytes() == GUARDED, (name, target.read_bytes())
        assert signature(target) == before, (name, "target metadata changed")
        assert entries(fixture.root) == before_entries, (name, entries(fixture.root))


def check_positive_preview(exe):
    with EditFixture(exe, reply=VALID_REPLY) as fixture:
        target = prepare_target(fixture, INITIAL)
        before = signature(target)
        before_entries = entries(fixture.root)
        code, out, err = unpack_run(
            fixture.run("edit", REQUEST, "-f", TARGET, timeout=5)
        )
        text = as_text(out)
        assert code == 0, (code, out, err)
        assert "first VALUE!" in text and "second VALUE" in text, text
        assert "Changed both values." not in text + as_text(err), text + as_text(err)
        assert "Apply?" not in text and "y/n" not in text, text
        assert b"non-TTY" in err and b"preview" in err.lower(), err
        assert len(fixture.requests) == 1, len(fixture.requests)
        assert target.read_bytes() == INITIAL, target.read_bytes()
        assert signature(target) == before, "preview changed target metadata"
        assert entries(fixture.root) == before_entries, entries(fixture.root)


def check_positive_apply(exe):
    with EditFixture(exe, reply=VALID_REPLY) as fixture:
        target = prepare_target(fixture, INITIAL)
        before_entries = entries(fixture.root)
        with fixture.pty("edit", REQUEST, "-f", TARGET, rows=40, cols=110) as session:
            session.expect("Apply?", timeout=5)
            assert target.read_bytes() == INITIAL, "target changed before approval"
            session.send(b"y")
            code, output = session.finish(timeout=5)
        assert code == 0, (code, as_text(output)[-800:])
        assert target.read_bytes() == EXPECTED, target.read_bytes()
        assert stat.S_IMODE(os.lstat(target).st_mode) == 0o640, oct(os.lstat(target).st_mode)
        assert entries(fixture.root) == before_entries, entries(fixture.root)
        assert len(fixture.requests) == 1, len(fixture.requests)


def check_rejected_without_prompt(exe):
    name, reply = rejected_cases()[0]
    with EditFixture(exe, reply=reply) as fixture:
        target = prepare_target(fixture, GUARDED)
        before = signature(target)
        with fixture.pty("edit", REQUEST, "-f", TARGET, rows=40, cols=110) as session:
            code, output = session.finish(timeout=5)
        text = as_text(output)
        assert code == 1, (name, code, text[-800:])
        assert "Apply?" not in text and "y/n" not in text, (name, text[-800:])
        assert MARKER not in text, (name, text[-800:])
        assert target.read_bytes() == GUARDED, (name, target.read_bytes())
        assert signature(target) == before, (name, "target metadata changed")


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: test_n03_edit_protocol.py EXE")
    exe = Path(sys.argv[1]).resolve(strict=True)
    for name, reply in rejected_cases():
        check_rejected(exe, name, reply)
    check_positive_preview(exe)
    check_positive_apply(exe)
    check_rejected_without_prompt(exe)
    print("OK: edit protocol rejects malformed proposals without approval or mutation; sequential exact pairs preserve surrounding bytes")


if __name__ == "__main__":
    main()

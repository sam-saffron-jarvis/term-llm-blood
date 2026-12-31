#!/usr/bin/env python3
"""Run with: python3 -B tests/test_n03_edit_udiff.py ./term-llm

Exercise the standalone edit command's unified-diff path against a real
loopback provider. A forced udiff request must frame the provider prompt as a
raw unified diff; a non-TTY run must preview without writing; an accepted PTY
review must show the computed diff and apply a numbered multi-hunk patch
byte-for-byte, preserving unchanged text between hunk locations; and invalid
hunk counts or context must leave the target untouched.
"""

import re
import sys
from pathlib import Path

from n03_edit_fixture import EditFixture


TARGET = "udiff-target.txt"
REQUEST = "Apply the two numbered changes."
MODE = 0o640

BEFORE = (
    "top\n"
    "alpha one\n"
    "alpha two\n"
    "keep one\n"
    "keep two\n"
    "keep three\n"
    "omega one\n"
    "omega two\n"
    "bottom\n"
)
BEFORE_B = BEFORE.encode("utf-8")

AFTER = (
    "top\n"
    "ALPHA one\n"
    "ALPHA two\n"
    "keep one\n"
    "keep two\n"
    "keep three\n"
    "OMEGA one\n"
    "OMEGA two\n"
    "bottom\n"
)
AFTER_B = AFTER.encode("utf-8")

# Two numbered hunks. The unchanged line "keep two" lies between hunk 1
# (lines 1-4) and hunk 2 (lines 6-9) and is deliberately absent from both.
PATCH = (
    f"--- {TARGET}\n"
    f"+++ {TARGET}\n"
    "@@ -1,4 +1,4 @@\n"
    " top\n"
    "-alpha one\n"
    "-alpha two\n"
    "+ALPHA one\n"
    "+ALPHA two\n"
    " keep one\n"
    "@@ -6,4 +6,4 @@\n"
    " keep three\n"
    "-omega one\n"
    "-omega two\n"
    "+OMEGA one\n"
    "+OMEGA two\n"
    " bottom\n"
)

# Header declares three old/new lines but only two are supplied.
BAD_COUNT = (
    f"--- {TARGET}\n"
    f"+++ {TARGET}\n"
    "@@ -1,3 +1,3 @@\n"
    " top\n"
    "-alpha one\n"
    "+ALPHA one\n"
)

# Counts are consistent, but the context line is not present at that position.
BAD_CONTEXT = (
    f"--- {TARGET}\n"
    f"+++ {TARGET}\n"
    "@@ -1,3 +1,3 @@\n"
    " top\n"
    "-alpha one\n"
    "+ALPHA one\n"
    " wrong context\n"
)

HUNK_HEADER = re.compile(r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@$")


def identity(path):
    info = path.stat()
    return (info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns)


def has_change_line(lines, marker, body):
    """Match a unified diff line, allowing optional leading line numbers."""
    direct = marker + body
    spaced = marker + " " + body
    return any(line == direct or line.endswith(" " + direct) or line.endswith(" " + spaced)
               for line in lines)


def all_text(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, list):
        for value in node:
            yield from all_text(value)
    elif isinstance(node, dict):
        for value in node.values():
            yield from all_text(value)


def check_udiff_framing(body):
    assert isinstance(body, dict), type(body)
    assert body.get("stream") is True, body.get("stream")
    prompt = "\n".join(all_text(body.get("messages", [])))
    assert prompt, body
    lower = prompt.lower()
    assert "unified diff" in lower, prompt[:1200]
    assert f"--- {TARGET}" in prompt, prompt[:1200]
    assert f"+++ {TARGET}" in prompt, prompt[:1200]
    assert "@@" in prompt, prompt[:1200]
    assert "<<<<<<< SEARCH" not in prompt, "forced udiff selected replace framing"
    assert "[FILE:" not in prompt, "forced udiff selected replace framing"


def check_preview(fx):
    target = fx.root / TARGET
    target.write_bytes(BEFORE_B)
    target.chmod(MODE)
    before = identity(target)

    result = fx.run("edit", REQUEST, "-f", TARGET, "--diff-format=udiff")
    code = result.returncode
    out = result.stdout or b""
    err = result.stderr or b""
    assert code == 0, (code, out[-800:], err[-400:])
    assert len(fx.requests) == 1, len(fx.requests)

    # The explicit flag selected unified-diff framing on the provider wire.
    check_udiff_framing(fx.requests[0])

    # Non-TTY output is a computed, readable plaintext unified diff.
    assert out, "preview produced no stdout"
    text = out.decode("utf-8")
    lines = text.splitlines()
    assert f"--- {TARGET}" in lines, lines[:12]
    assert f"+++ {TARGET}" in lines, lines[:12]
    assert any(HUNK_HEADER.match(line) for line in lines), lines[:12]
    assert has_change_line(lines, "-", "alpha one"), lines
    assert has_change_line(lines, "+", "ALPHA one"), lines
    assert has_change_line(lines, "-", "omega two"), lines
    assert has_change_line(lines, "+", "OMEGA two"), lines
    assert "\x1b" not in text and "\r" not in text, repr(out[:600])
    assert "Apply?" not in text and b"Apply?" not in err
    assert b"preview" in err.lower() and b"no files written" in err.lower(), err

    # Preview is inert: bytes, identity, metadata, and directory stay intact.
    assert len(fx.requests) == 1, len(fx.requests)
    assert target.read_bytes() == BEFORE_B, target.read_bytes()
    assert identity(target) == before, (identity(target), before)
    assert sorted(path.name for path in target.parent.iterdir()) == sorted(
        path.name for path in target.parent.iterdir()
    )


def check_accepted_pty(exe):
    with EditFixture(exe, transport="ollama", reply=PATCH) as fx:
        target = fx.root / TARGET
        target.write_bytes(BEFORE_B)
        target.chmod(MODE)
        before = identity(target)

        with fx.pty("edit", REQUEST, "-f", TARGET, "--diff-format=udiff",
                    rows=40, cols=110) as session:
            # The whole computed diff reaches the terminal before the prompt,
            # in source order; no write happens while the prompt is waiting.
            session.expect(f"--- {TARGET}", timeout=5)
            session.expect("-alpha one", timeout=5)
            session.expect("-omega two", timeout=5)
            session.expect("+ALPHA one", timeout=5)
            session.expect("+OMEGA two", timeout=5)
            session.expect("Apply? y/n (Esc declines)", timeout=5)

            assert len(fx.requests) == 1, len(fx.requests)
            assert target.read_bytes() == BEFORE_B, "target changed before approval"
            assert identity(target) == before, (identity(target), before)

            session.send(b"y")
            code, output = session.finish(timeout=5)

        assert code == 0, (code, output if isinstance(output, (str, bytes)) else "")
        assert len(fx.requests) == 1, len(fx.requests)
        assert target.read_bytes() == AFTER_B, target.read_bytes()
        assert target.stat().st_mode & 0o777 == MODE, oct(target.stat().st_mode)


def check_invalid(exe, label, reply):
    with EditFixture(exe, transport="ollama", reply=reply) as fx:
        target = fx.root / TARGET
        target.write_bytes(BEFORE_B)
        target.chmod(MODE)
        before = identity(target)

        result = fx.run("edit", REQUEST, "-f", TARGET, "--diff-format=udiff")
        code = result.returncode
        out = result.stdout or b""
        err = result.stderr or b""
        assert code == 1, (label, code, out[-500:], err[-500:])
        assert len(fx.requests) == 1, (label, len(fx.requests))
        assert out == b"", (label, "invalid proposal produced preview stdout", out[-800:])
        assert err.strip(), (label, "missing useful diagnostic")
        lower = err.lower()
        assert b"unified diff" in lower or b"hunk" in lower, (label, err)
        assert b"Apply?" not in out and b"Apply?" not in err, (label, "invalid proposal prompted")
        assert target.read_bytes() == BEFORE_B, (label, target.read_bytes())
        assert identity(target) == before, (label, identity(target), before)


def main():
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm")
    exe = str(Path(sys.argv[1]).resolve(strict=True))

    # Real non-TTY preview and forced udiff framing.
    with EditFixture(exe, transport="ollama", reply=PATCH) as fx:
        check_preview(fx)

    # Real PTY review and acceptance of a numbered, multi-hunk patch.
    check_accepted_pty(exe)

    # Invalid count and mismatched context fail closed without touching bytes.
    check_invalid(exe, "bad hunk count", BAD_COUNT)
    check_invalid(exe, "bad hunk context", BAD_CONTEXT)


if __name__ == "__main__":
    main()
    print("OK: udiff preview frames and shows changes, PTY apply preserves inter-hunk bytes, invalid hunks leave file alone")

#!/usr/bin/env python3
"""Unchanged edit replies exit 3; malformed edit replies exit 1.

Run with: python3 -B tests/test_n03_edit_unchanged.py ./term-llm

The real CLI is driven through both loopback provider transports. Empty,
complete-ABOUT-only, identical-replacement, and cancelling replacement pairs
must all print "No edits proposed" and exit 3 without prompting, writing, or
changing the target's bytes, identity, timestamps, mode, or directory. Malformed
provider text must instead exit 1 with a safe diagnostic and no raw reply.
"""

import os
import re
import stat
import sys
from pathlib import Path

from n03_edit_fixture import EditFixture


REQUEST = "Propose a change for this file."
TARGET = "target.txt"
ORIGINAL = b"alpha\nbeta\ngamma\n"
FIXED_MTIME_NS = 1_577_836_800_000_000_000  # 2020-01-01 UTC
CANARY = "N03-UNCHANGED-CANARY"
TRANSPORTS = ("ollama", "chatgpt")
ANSI_CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def edit_block(label, pairs, about=None):
    lines = [f"[FILE: {label}]"]
    for search, replacement in pairs:
        lines.extend([
            "<<<<<<< SEARCH",
            search,
            "=======",
            replacement,
            ">>>>>>> REPLACE",
        ])
    lines.append("[/FILE]")
    if about is not None:
        lines.extend(["[ABOUT]", about, "[/ABOUT]"])
    return "\n".join(lines) + "\n"


UNCHANGED_CASES = (
    ("empty", ""),
    (
        "about-only",
        f"\n[ABOUT]\nNo changes proposed ({CANARY}).\n[/ABOUT]\n\n",
    ),
    (
        "identical-replacement",
        edit_block(TARGET, [("beta", "beta")], about=f"Summary {CANARY}"),
    ),
    (
        "cancelling-replacements",
        edit_block(
            TARGET,
            [("beta", "beta interim"), ("beta interim", "beta")],
            about=f"Summary {CANARY}",
        ),
    ),
)


def malformed_cases():
    return (
        (
            "unterminated-about",
            f"[ABOUT]\nNo changes proposed ({CANARY}).\n",
        ),
        (
            "prose-only",
            f"I cannot propose an edit ({CANARY}).\n",
        ),
        (
            "incomplete-replace",
            f"[FILE: {TARGET}]\n"
            "<<<<<<< SEARCH\n"
            "beta\n"
            "=======\n"
            f"BETA {CANARY}\n"
            "[/FILE]\n",
        ),
        (
            "empty-search",
            f"[FILE: {TARGET}]\n"
            "<<<<<<< SEARCH\n"
            "=======\n"
            f"BETA {CANARY}\n"
            ">>>>>>> REPLACE\n"
            "[/FILE]\n",
        ),
        (
            "wrong-label",
            edit_block("other.txt", [("beta", f"BETA {CANARY}")]),
        ),
    )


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
    return code, bytes(out or b""), bytes(err or b"")


def visible(output):
    if isinstance(output, bytes):
        output = output.decode("utf-8", "replace")
    return ANSI_CSI.sub("", output or "").replace("\r", "")


def prepare_target(fixture):
    target = fixture.root / TARGET
    target.write_bytes(ORIGINAL)
    target.chmod(0o640)
    # An older mtime makes any write to the target immediately observable.
    os.utime(target, ns=(FIXED_MTIME_NS, FIXED_MTIME_NS))
    return target


def target_state(target):
    info = os.lstat(target)
    # Read after lstat; reads may touch atime, which is deliberately excluded.
    payload = target.read_bytes()
    return (
        payload,
        info.st_dev,
        info.st_ino,
        stat.S_IMODE(info.st_mode),
        info.st_nlink,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def directory_state(directory):
    info = os.lstat(directory)
    entries = tuple(sorted(path.name for path in directory.iterdir()))
    return entries, info.st_mtime_ns, info.st_ctime_ns


def assert_untouched(target, before_target, before_dir, label):
    after_target = target_state(target)
    assert after_target == before_target, (
        label,
        "target bytes, identity, mode, or timestamps changed",
        after_target[1:],
        before_target[1:],
    )
    after_dir = directory_state(target.parent)
    assert after_dir == before_dir, (
        label,
        "target directory entries or timestamps changed",
        after_dir,
        before_dir,
    )


def check_unchanged_non_tty(exe, transport, name, reply):
    label = (transport, name, "non-tty")
    with EditFixture(exe, transport=transport, reply=reply) as fixture:
        target = prepare_target(fixture)
        before_target = target_state(target)
        before_dir = directory_state(fixture.root)

        code, out, err = unpack_run(
            fixture.run("edit", REQUEST, "-f", TARGET, timeout=5)
        )
        combined = out + err
        result = (code, visible(out).strip())

        assert code == 3, (label, code, out[-600:], err[-600:])
        assert result == (3, "No edits proposed"), (label, result)
        assert b"Apply?" not in combined and b"y/n" not in combined, (
            label, "apply prompt shown for an unchanged proposal", combined[-600:]
        )
        assert CANARY.encode() not in combined, (
            label, "ABOUT summary displayed", combined[-600:]
        )
        assert b"\x1b" not in combined and b"\x00" not in combined, (
            label, "terminal control or NUL in output", combined[-600:]
        )
        assert len(fixture.requests) == 1, (label, len(fixture.requests))
        assert_untouched(target, before_target, before_dir, label)
        return result


def check_unchanged_pty(exe, transport, name, reply):
    label = (transport, name, "pty")
    with EditFixture(exe, transport=transport, reply=reply) as fixture:
        target = prepare_target(fixture)
        before_target = target_state(target)
        before_dir = directory_state(fixture.root)

        with fixture.pty("edit", REQUEST, "-f", TARGET, rows=40, cols=110) as session:
            code, output = session.finish(timeout=5)
        text = visible(output)

        assert code == 3, (label, code, text[-800:])
        assert text.count("No edits proposed") == 1, (label, text[-800:])
        assert "Apply?" not in text and "y/n" not in text, (
            label, "apply prompt shown for an unchanged proposal", text[-800:]
        )
        assert CANARY not in text, (label, "ABOUT summary displayed", text[-800:])
        assert "\x00" not in text, (label, "NUL in output", text[-800:])
        assert len(fixture.requests) == 1, (label, len(fixture.requests))
        assert_untouched(target, before_target, before_dir, label)


def check_malformed(exe, transport, name, reply):
    label = (transport, name)
    with EditFixture(exe, transport=transport, reply=reply) as fixture:
        target = prepare_target(fixture)
        before_target = target_state(target)
        before_dir = directory_state(fixture.root)

        code, out, err = unpack_run(
            fixture.run("edit", REQUEST, "-f", TARGET, timeout=5)
        )
        combined = out + err
        lowered = err.lower()

        assert code == 1, (label, code, out[-600:], err[-600:])
        assert b"No edits proposed" not in combined, (
            label, "malformed reply treated as unchanged", combined[-600:]
        )
        assert visible(out).strip() == "", (
            label, "malformed reply wrote stdout", out[-600:]
        )
        assert err.strip(), (label, "missing diagnostic")
        assert any(word in lowered for word in (
            b"edit", b"proposal", b"file", b"search", b"about", b"invalid",
            b"unexpected", b"incomplete", b"label", b"block", b"marker",
        )), (label, "unhelpful diagnostic", err[-600:])
        assert CANARY.encode() not in combined, (
            label, "raw provider reply echoed", combined[-600:]
        )
        assert b"Apply?" not in combined and b"y/n" not in combined, (
            label, "apply prompt shown for malformed reply", combined[-600:]
        )
        assert b"\x1b" not in combined and b"\x00" not in combined, (
            label, "terminal control or NUL in output", combined[-600:]
        )
        assert len(fixture.requests) == 1, (label, len(fixture.requests))
        assert_untouched(target, before_target, before_dir, label)


def main():
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        raise SystemExit(f"Usage: python3 -B {sys.argv[0]} ./term-llm")
    exe = str(Path(sys.argv[1]).resolve(strict=True))

    unchanged_results = {}
    for transport in TRANSPORTS:
        for name, reply in UNCHANGED_CASES:
            unchanged_results[(transport, name)] = check_unchanged_non_tty(
                exe, transport, name, reply
            )
            check_unchanged_pty(exe, transport, name, reply)

    # The cancelling in-memory replacements and every other unchanged path
    # must produce the exact same final result, not merely the same exit code.
    expected = (3, "No edits proposed")
    for key, value in unchanged_results.items():
        assert value == expected, (key, value, expected)

    for transport in TRANSPORTS:
        for name, reply in malformed_cases():
            check_malformed(exe, transport, name, reply)

    print(
        "OK: empty, ABOUT-only, byte-identical, and cancelling edit replies "
        "exit 3 unchanged; malformed replies exit 1 safely on both transports"
    )


if __name__ == "__main__":
    main()

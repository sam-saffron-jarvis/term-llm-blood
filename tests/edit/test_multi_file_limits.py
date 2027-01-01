#!/usr/bin/env python3
"""Exercise Blood's coordinated edit limits against an isolated loopback provider.

Run with: python3 -B tests/edit/test_multi_file_limits.py ./term-llm
"""

import re
import sys
from pathlib import Path

from multi_file_edit_fixture import Fixture


KIB = 1024
BODY_MARKER = b"PRIVATE-A41-LIMIT-SNAPSHOT"
REQUEST = "Replace the synthetic marker with a short note."
REPLY = "[ABOUT]\nNo changes needed.\n[/ABOUT]\n"


def file_state(path):
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_mode, info.st_mtime_ns, info.st_ctime_ns


def assert_rejected(exe, label, files, diagnostic_patterns):
    with Fixture(exe, files, REPLY) as fx:
        paths = {name: fx.root / name for name in files}
        states = {name: file_state(path) for name, path in paths.items()}
        entries = set(fx.root.iterdir())
        targets = [arg for name in files for arg in ("-f", name)]

        result = fx.run("--diff-format=replace", "--dry-run", *targets, REQUEST)

        assert not fx.posted.is_set() and not fx.requests, (label, "provider POST")
        assert result.returncode == 1, (label, "unexpected status", result.returncode)
        assert result.stdout == b"", (label, "unexpected stdout preview")
        err = result.stderr
        assert err.strip() and len(err) <= 1024, (label, "missing or oversized diagnostic")
        assert all(32 <= ch <= 126 or ch in b"\r\n\t" for ch in err), (
            label, "diagnostic contains terminal controls",
        )
        for marker in (BODY_MARKER, REQUEST.encode(), str(fx.root).encode(),
                       *(name.encode() for name in files)):
            assert marker not in err, (label, "diagnostic disclosed fixture data")
        for pattern in diagnostic_patterns:
            assert re.search(pattern, err, re.IGNORECASE), (label, "wrong diagnostic", err)

        assert set(fx.root.iterdir()) == entries, (label, "workspace entries changed")
        for name, path in paths.items():
            assert path.read_bytes() == files[name], (label, "file bytes changed", name)
            assert file_state(path) == states[name], (label, "file metadata changed", name)


def check_target_limit(exe):
    files = {f"count-private-{i}.txt": BODY_MARKER + b"\n" for i in range(9)}
    assert_rejected(exe, "ninth literal target", files, (
        rb"\b(?:8|eight)\b",
        rb"\b(?:target|file)s?\b",
        rb"\b(?:at most|maximum|limit|too many)\b",
    ))


def snapshot(size):
    prefix = BODY_MARKER + b"\n"
    lines, tail = divmod(size - len(prefix) - 1, KIB)
    return prefix + (b"a" * (KIB - 1) + b"\n") * lines + b"a" * tail + b"\n"


def check_aggregate_limit(exe):
    # Cross the aggregate by one byte using only individually legal targets.
    files = {
        f"aggregate-private-{i}.txt": snapshot(size)
        for i, size in enumerate((175 * KIB, 175 * KIB, 162 * KIB + 1))
    }
    assert all(len(body) < 256 * KIB for body in files.values())
    assert sum(map(len, files.values())) == 512 * KIB + 1
    assert_rejected(exe, "aggregate snapshots", files, (
        rb"\b(?:512\s*kib|524288(?:\s+bytes)?)\b",
        rb"\b(?:aggregate|combined|total|snapshots)\b",
    ))


def main():
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        raise SystemExit(f"Usage: python3 -B {sys.argv[0]} ./term-llm")
    exe = str(Path(sys.argv[1]).resolve(strict=True))
    check_target_limit(exe)
    check_aggregate_limit(exe)
    print("OK: coordinated edit target count and aggregate byte limits fail before POST")


if __name__ == "__main__":
    main()

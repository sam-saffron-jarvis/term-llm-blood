#!/usr/bin/env python3
"""A second-target preparation failure must not publish either edit.

Run with: python3 -B tests/edit/test_multi_file_prepare.py ./term-llm
"""

import resource
import signal
import sys
from pathlib import Path

from multi_file_edit_fixture import Fixture


LIMIT = 64
FIRST = "left/first.txt"
SECOND = "right/second.txt"
BEFORE = {FIRST: b"first original\n", SECOND: b"second original\n"}
AFTER = {
    FIRST: b"first replacement\n",
    SECOND: b"second replacement: " + b"0123456789" * 6 + b"\n",
}


def limit_child_file_size():
    # exec preserves SIG_IGN; crossing the limit must fail a write, not kill
    # the CLI before it can clean up. Pipes and the PTY are not regular files.
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (LIMIT, LIMIT))


def target_state(path):
    info = path.lstat()
    return (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns,
            path.read_bytes())


def check_prepare_failure(exe):
    assert max(map(len, BEFORE.values())) <= LIMIT
    assert len(AFTER[FIRST]) <= LIMIT < len(AFTER[SECOND])
    reply = "".join(
        f"[FILE: {name}]\n<<<<<<< SEARCH\n{original.decode('ascii')}"
        f"=======\n{AFTER[name].decode('ascii')}>>>>>>> REPLACE\n[/FILE]\n"
        for name, original in BEFORE.items()
    )
    with Fixture(exe, BEFORE, reply) as fx:
        paths = {name: fx.root / name for name in BEFORE}
        original_states = {name: target_state(path) for name, path in paths.items()}

        def assert_untouched():
            for name, path in paths.items():
                assert target_state(path) == original_states[name], name
                entries = sorted(entry.name for entry in path.parent.iterdir())
                assert entries == [path.name], (name, entries)

        with fx.pty("--diff-format=replace", "-f", FIRST, "-f", SECOND,
                    "Replace both lines", rows=40, cols=100,
                    preexec_fn=limit_child_file_size) as session:
            # Every changed line fits unwrapped, so require the exact proposed
            # bytes for both files, including the oversized replacement.
            for name in BEFORE:
                label = name.encode("ascii")
                session.expect(b"--- " + label)
                session.expect(b"+++ " + label)
                session.expect(b"-" + BEFORE[name].rstrip(b"\n"))
                session.expect(b"+" + AFTER[name].rstrip(b"\n"))
            session.expect(b"Apply? y/n")
            assert len(fx.requests) == 1, len(fx.requests)
            assert_untouched()
            session.send(b"y")
            code, output = session.finish()
        assert code == 1, (code, output[-1600:])
        assert len(fx.requests) == 1, len(fx.requests)
        assert_untouched()


def main():
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        raise SystemExit(f"Usage: python3 -B {sys.argv[0]} ./term-llm")
    check_prepare_failure(str(Path(sys.argv[1]).resolve(strict=True)))
    print("OK: second-target preparation failure leaves both originals intact")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Keep explicitly attached reference files out of coordinated edit scope."""

import json
import sys
from pathlib import Path

from multi_file_edit_fixture import Fixture


TARGETS = ("a.txt", "b.txt")
REFERENCE = "context.txt"
PRIVATE = 'A41 private reference with "quotes" and \\slashes'
FILES = {"a.txt": b"alpha\n", "b.txt": b"beta\n", REFERENCE: (PRIVATE + "\n").encode()}
REQUEST = "Uppercase the two selected files using the reference"
ARGS = ("--diff-format=replace", "-f", TARGETS[0], "-c", REFERENCE,
        "-f", TARGETS[1], REQUEST)


def block(label, old, new):
    return (f"[FILE: {label}]\n<<<<<<< SEARCH\n{old}\n=======\n"
            f"{new}\n>>>>>>> REPLACE\n[/FILE]\n")


VALID = block(TARGETS[0], "alpha", "ALPHA") + "\n" + block(TARGETS[1], "beta", "BETA")
INVALID = VALID + "\n" + block(REFERENCE, PRIVATE, "A41 reference must not change")


def file_state(root):
    state = {}
    for name in FILES:
        path = root / name
        st = path.stat()
        state[name] = (path.read_bytes(), st.st_dev, st.st_ino, st.st_mode,
                       st.st_nlink, st.st_mtime_ns, st.st_ctime_ns)
    return state


def check_request(fixture):
    assert len(fixture.requests) == 1, len(fixture.requests)
    (request,) = fixture.requests
    assert request["stream"] is True
    (user,) = [message for message in request["messages"] if message["role"] == "user"]
    payload = json.loads(user["content"])
    assert payload["targets"] == [
        {"target": name, "snapshot": FILES[name].decode(), "first": 0, "last": 0}
        for name in TARGETS
    ], payload["targets"]
    context = payload["read_only_context"]
    assert f"[CONTEXT: {REFERENCE}]\n{PRIVATE}\n[/CONTEXT]" in context, context
    assert context.count(PRIVATE) == 1, context
    assert payload["request"] == REQUEST, payload["request"]


def check_preview(exe):
    with Fixture(exe, FILES, VALID) as fixture:
        before = file_state(fixture.root)
        result = fixture.run("--dry-run", *ARGS)
        assert result.returncode == 0, result
        check_request(fixture)
        for line in (b"--- a.txt", b"--- b.txt", b"+ALPHA", b"+BETA"):
            assert line in result.stdout.splitlines(), (line, result.stdout)
        assert b"--- context.txt" not in result.stdout, result.stdout
        assert PRIVATE.encode() not in result.stdout + result.stderr, result
        assert file_state(fixture.root) == before, "valid preview changed a file"


def check_context_rejected(exe, *, interactive):
    with Fixture(exe, FILES, INVALID) as fixture:
        before = file_state(fixture.root)
        if interactive:
            # Without --dry-run, rejection must precede the whole-batch prompt.
            with fixture.pty(*ARGS) as cli:
                status, output = cli.finish()
        else:
            result = fixture.run("--dry-run", *ARGS)
            status = result.returncode
            assert result.stdout == b"", result.stdout
            output = result.stderr
        assert status == 1, (interactive, status, output)
        assert output.strip(), (interactive, "missing rejection diagnostic")
        for marker in (b"--- a.txt", b"--- b.txt", b"--- context.txt", b"+ALPHA", b"+BETA",
                       b"Apply?", b"A41 reference must not change", PRIVATE.encode()):
            assert marker not in output, (interactive, marker, output)
        check_request(fixture)
        assert file_state(fixture.root) == before, "rejected proposal changed a file"


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: test_multi_file_context.py EXE")
    exe = Path(sys.argv[1]).resolve(strict=True)
    check_preview(exe)
    for interactive in (False, True):
        check_context_rejected(exe, interactive=interactive)
    print("OK: coordinated edit context is sent once and remains read-only")


if __name__ == "__main__":
    main()

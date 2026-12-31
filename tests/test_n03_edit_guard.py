#!/usr/bin/env python3
"""Guarded edit ranges: repeated text, out-of-scope rejection, pre-POST bounds.

Run with python3 -B tests/test_n03_edit_guard.py ./term-llm.
"""

import sys
from pathlib import Path

from n03_edit_fixture import EditFixture


EXE = str(Path(sys.argv[1]).resolve())
TARGET = "notes/guard.txt"
REQUEST = "Change only the selected line."

# Line 3 is the single repeated line inside the bounded range 2-5; lines 1,
# 6, and 7 repeat the same text outside and must stay byte-identical.
BOUNDED_BEFORE = "repeat\nkeep\nrepeat\nsame-old\nkeep\nrepeat\nrepeat\n"
BOUNDED_SPEC = f"{TARGET}:2-5"
BOUNDED_AFTER = "repeat\nkeep\nREPEATED\nsame-old\nkeep\nrepeat\nrepeat\n"

# Line 4 is the single "dup" inside the open-ended range 3-; line 1 is an
# identical copy outside and must stay byte-identical.
OPEN_BEFORE = "dup\nstay\nkeep\ndup\nopen-old\nkeep\n"
OPEN_SPEC = f"{TARGET}:3-"
OPEN_AFTER = "dup\nstay\nkeep\nDUP\nopen-old\nkeep\n"

UDIFF_REPLY = f"""--- {TARGET}
+++ {TARGET}
@@ -1,1 +1,1 @@
-dup
+DUP
"""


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


def replace_reply(label, search, replacement):
    return (
        f"[FILE: {label}]\n"
        "<<<<<<< SEARCH\n"
        f"{search}\n"
        "=======\n"
        f"{replacement}\n"
        ">>>>>>> REPLACE\n"
        "[/FILE]\n"
    )


def write_target(fx, content):
    target = fx.root / TARGET
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content.encode("utf-8"))
    assert target.read_bytes() == content.encode("utf-8")
    return target


def assert_target_only(target, expected):
    assert target.read_bytes() == expected.encode("utf-8"), target.read_bytes()
    assert sorted(p.name for p in target.parent.iterdir()) == ["guard.txt"], (
        list(target.parent.iterdir())
    )


def assert_no_requests(fx):
    assert fx.requests == [], fx.requests
    assert not fx.started.is_set(), "provider POST started before validation"


def assert_error(err, words):
    text = err.decode("utf-8", "replace").lower()
    assert text.strip(), err
    assert any(word in text for word in words), err


def apply_with_range(before, spec, search, replacement, expected):
    with EditFixture(
        EXE,
        transport="ollama",
        reply=replace_reply(TARGET, search, replacement),
    ) as fx:
        target = write_target(fx, before)
        with fx.pty("edit", REQUEST, "-f", spec, rows=40, cols=110) as p:
            p.expect("Apply? y/n")
            assert target.read_bytes() == before.encode("utf-8"), target.read_bytes()
            p.send(b"y")
            code, output = p.finish()
        assert code == 0, (code, output)
        assert_target_only(target, expected)
        assert len(fx.requests) == 1, fx.requests


def outside_search_fails(before, spec, search):
    with EditFixture(
        EXE,
        transport="ollama",
        reply=replace_reply(TARGET, search, "OUTSIDE-CHANGED"),
    ) as fx:
        target = write_target(fx, before)
        proc = fx.run("edit", REQUEST, "-f", spec, "--dry-run")
        code, out, err = unpack_run(proc)
        assert code == 1, (code, out[-800:], err[-500:])
        assert out == b"", out[-500:]
        assert len(fx.requests) == 1, fx.requests
        assert_error(err, ("search", "match", "found", "failed"))
        assert_target_only(target, before)
        combined = out + err
        assert b"OUTSIDE-CHANGED" not in combined, combined[-800:]


def guarded_udiff_rejected():
    with EditFixture(EXE, transport="ollama", reply=UDIFF_REPLY) as fx:
        target = write_target(fx, BOUNDED_BEFORE)
        for spec in (f"{TARGET}:2-5", f"{TARGET}:3-", f"{TARGET}:-4"):
            proc = fx.run(
                "edit", REQUEST, "-f", spec, "--diff-format=udiff", "--dry-run"
            )
            code, out, err = unpack_run(proc)
            assert code == 1, (spec, code, out[-800:], err[-500:])
            assert out == b"", out[-500:]
            assert_error(err, ("udiff", "unified", "range", "guard", "line"))
            assert_no_requests(fx)
            assert_target_only(target, BOUNDED_BEFORE)


def invalid_bounds_leave_target():
    bad_specs = (
        ("zero start", f"{TARGET}:0-2"),
        ("zero end", f"{TARGET}:2-0"),
        ("zero open start", f"{TARGET}:0-"),
        ("zero open end", f"{TARGET}:-0"),
        ("inverted", f"{TARGET}:5-3"),
        ("end past eof", f"{TARGET}:1-8"),
        ("open end past eof", f"{TARGET}:-8"),
        ("open start past eof", f"{TARGET}:8-"),
    )
    with EditFixture(EXE, transport="ollama", reply="unused") as fx:
        target = write_target(fx, BOUNDED_BEFORE)
        for name, spec in bad_specs:
            proc = fx.run("edit", REQUEST, "-f", spec, "--dry-run")
            code, out, err = unpack_run(proc)
            assert code == 1, (name, code, out[-800:], err[-500:])
            assert out == b"", (name, out[-500:])
            assert_error(err, ("range", "line", "bound", "positive", "eof", "end"))
            assert_no_requests(fx)
            assert_target_only(target, BOUNDED_BEFORE)


def main():
    apply_with_range(
        BOUNDED_BEFORE, BOUNDED_SPEC, "repeat", "REPEATED", BOUNDED_AFTER
    )
    apply_with_range(OPEN_BEFORE, OPEN_SPEC, "dup", "DUP", OPEN_AFTER)
    outside_search_fails(BOUNDED_BEFORE, BOUNDED_SPEC, "repeat\nrepeat")
    outside_search_fails(OPEN_BEFORE, OPEN_SPEC, "dup\nstay")
    guarded_udiff_rejected()
    invalid_bounds_leave_target()
    print(
        "OK: guard ranges replace only selected repeated text, outside SEARCH fails, "
        "guarded udiff/invalid bounds make no POST and leave target untouched"
    )


if __name__ == "__main__":
    main()

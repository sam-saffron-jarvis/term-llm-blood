#!/usr/bin/env python3
"""Cancel the exec selector without approving an action."""

from selector_driver import Session, ITEMS


# Keep the suggested commands harmless; redirect each one's output to a marker
# so execution is detectable even if a regression sends nothing to stdout.
MARKER = "unexpected-execution.txt"
items = [dict(item, command=f"{item['command']} > {MARKER}") for item in ITEMS]

for name, key in (("Esc", b"\x1b"), ("q", b"q"), ("Ctrl-C", b"\x03"), ("Ctrl-D", b"\x04")):
    with Session(items=items, stdout_pipe=True) as s:
        s.expect("something else...")
        # Send just one key, with no Enter, confirmation, or PTY closure.
        s.send(key)
        status = s.finish()
        assert status == 0, (name, status, s.text)
        assert not (s.root / MARKER).exists(), (name, "suggestion executed", s.text)
        assert s.stdout == b"", (name, "unexpected stdout", s.stdout)
        assert len(s.requests) == 1, (name, "unexpected provider request count", len(s.requests))

print("OK")

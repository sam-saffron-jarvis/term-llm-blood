#!/usr/bin/env python3
"""Provider controls must not reach the ask TTY or erase visible text."""

from ask_driver import Ask


CSI_PREFIX = "\x1b[?9876"
OSC_PAYLOAD = "7777;ask-control-probe"
C0_CONTROLS = "\x00\x08\r\x7f"


def main():
    # Split both escapes across provider deltas, not just HTTP chunks, so
    # partial renders and the completed answer must both filter them.
    turns = [[
        "Before " + CSI_PREFIX,
        "h\x1b]" + OSC_PAYLOAD,
        "\x07after.\n\nCafé la" + C0_CONTROLS + "tency: 42 ms.",
    ]]
    with Ask(turns=turns, tty=True, split=19) as s:
        assert s.finish() == 0, "ask failed against the stream fixture"
        assert len(s.requests) == 1, "expected exactly one fixture request"

        # Do not use the ANSI-stripped text view to detect a leak. Ordinary
        # renderer escapes and CRLF are valid, so match fixture-specific bytes.
        for label, needle in (
            ("CSI prefix", CSI_PREFIX.encode()),
            ("OSC payload", OSC_PAYLOAD.encode()),
            ("BEL", b"\x07"),
            ("NUL", b"\x00"),
            ("backspace", b"\x08"),
            ("embedded carriage return", b"la\rtency"),
            ("DEL", b"\x7f"),
        ):
            assert needle not in s.stdout, f"provider {label} reached the TTY"
        assert "Before after." in s.text, "text around escapes was lost or changed"
        assert "Café latency: 42 ms." in s.text, "text around controls was lost or changed"


if __name__ == "__main__":
    main()
    print("OK: ask filters provider controls on TTY and retains visible text")

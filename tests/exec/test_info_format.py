#!/usr/bin/env python3
"""Check rendered help: python3 -B tests/exec/test_info_format.py ./term-llm."""

import re

from info_viewer_driver import Info


MARKDOWN = """## Format check ##

Demonstrates **bold words** and `sample.txt`.

* Star item
- Dash item

```sh
: '**literal fence text**'
```
"""
SGR = rb"\x1b\[[0-9;:]*m"


def expect_style(raw, token, rgb, *, bold=False):
    # Anchor the color to content rather than counting selector/spinner SGRs.
    # Combined and separate SGRs, and semicolon/colon truecolor syntax, are OK.
    prefix = rb"((?:" + SGR + rb")+)" + re.escape(token)
    channels = rb"[;:]".join(str(channel).encode() for channel in rgb)
    foreground = rb"(?:\[|;)38[;:]2[;:]:?" + channels + rb"(?:[;m]|$)"
    for styles in re.findall(prefix, raw):
        if re.search(foreground, styles) and (
            not bold or re.search(rb"(?:\[|;)1[;m]", styles)
        ):
            return
    raise AssertionError(f"missing style for {token!r}: RGB {rgb}, bold={bold}")


# Deliver one complete Markdown delta so failures cannot be attributed to
# rendering a partial Markdown delimiter while streaming.
with Info(parts=[MARKDOWN], env={"COLORTERM": "truecolor"}) as s:
    s.open()
    for line in (
        "## Format check",  # The heading prefix is intentionally visible in Go.
        "Demonstrates bold words and sample.txt.",
        "• Star item",
        "• Dash item",
        ": '**literal fence text**'",
        "q/Esc/Enter to exit",
    ):
        s.expect(line)

    transcript = s.text
    for markup in (
        "## Format check ##", "**bold words**", "`sample.txt`", "* Star item", "- Dash item", "```",
    ):
        assert markup not in transcript, (markup, transcript)

    expect_style(s.raw, b"##", (131, 165, 152))
    expect_style(s.raw, b"Demonstrates", (235, 219, 178))
    expect_style(s.raw, b"bold", (184, 187, 38), bold=True)
    expect_style(s.raw, b"sample.txt", (184, 187, 38))
    # Chroma separates the shell builtin from the quoted string.
    expect_style(s.raw, b": ", (248, 248, 242))
    expect_style(s.raw, b"'**literal fence text**'", (230, 219, 116))

    s.leave()
    s.send("q")
    assert s.finish() == 0, s.text

print("OK: Markdown help renders with the captured truecolor palette")

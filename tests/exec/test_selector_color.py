#!/usr/bin/env python3
"""Check exec PTY colors and capture labels: python3 -B tests/exec/test_selector_color.py ./term-llm."""

import re

from selector_driver import ITEMS, Session


SGR = re.compile(rb"\x1b\[([0-9;:]*)m")
COLOR = re.compile(rb"(?:^|[;:])(?:[34][0-8]|58|9[0-7]|10[0-7])(?:[;:]|$)")
RGB = re.compile(rb"(?:^|;)(?:38|48)[;:]2[;:](?::)?[0-9]+[;:][0-9]+[;:][0-9]+(?:[;:]|$)")
HEADING = "Select a command to run"

for no_color in (False, True):
    env = {"COLORTERM": "truecolor"}
    if no_color:
        env["NO_COLOR"] = "1"
    with Session(delay=0.25, env=env) as s:
        # Stable labels from go-wait and go-menu; ignore elapsed time, colors,
        # whitespace, and how the terminal updates individual lines.
        s.expect("Thinking")
        s.expect("(esc to cancel)")
        s.expect(HEADING)
        s.expect("[i] info")
        for item in ITEMS:
            s.expect(item["command"])
            s.expect(item["explanation"])
        s.expect("something else...")

        # Check the raw PTY stream, not s.text (which strips ANSI). Cursor
        # controls and non-color SGR such as bold are not color escapes.
        spinner, _, menu = s.raw.partition(HEADING.encode())
        for phase, raw in (("spinner", spinner), ("selector", menu)):
            styles = SGR.findall(raw)
            if no_color:
                assert not any(COLOR.search(style) for style in styles), (phase, styles)
            else:
                assert any(RGB.search(style) for style in styles), (phase, styles)

        s.send("q")
        assert s.finish() == 0, s.text

print("OK")

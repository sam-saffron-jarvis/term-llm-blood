#!/usr/bin/env python3
"""Check plain command help: python3 -B tests/exec/test_info_nocolor.py ./term-llm."""

import re

from info_viewer_driver import Info


SGR = re.compile(rb"\x1b\[([0-9;:]*)m")
PALETTE = re.compile(rb"(?:^|[;:])(?:3[0-8]|4[0-8]|58|9[0-7]|10[0-7])(?:[;:]|$)")
HELP = """## What this does

Count **records** with `wc -l`.

- Keep the input unchanged.

```text
literal *example*
```
"""

with Info(parts=[HELP], env={"NO_COLOR": "1", "COLORTERM": "truecolor"}) as s:
    s.open()
    s.expect("What this does")
    s.expect("Count records with wc -l.")
    s.expect("• Keep the input unchanged.")
    s.expect("literal *example*")
    s.expect("q/Esc/Enter to exit")
    assert "```" not in s.text, s.text

    s.leave()
    s.send("q")
    assert s.finish() == 0, s.text

    # Non-color SGR (such as reverse) and cursor controls are still allowed.
    colors = [style for style in SGR.findall(s.raw) if PALETTE.search(style)]
    assert not colors, colors

print("OK: command help is readable without palette colors")

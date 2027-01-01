#!/usr/bin/env python3
"""Check Ask Markdown in a real PTY: python3 -B tests/render/test_markdown_structures.py ./term-llm."""

import re
import sys
import unittest

from ask_driver import Ask


MARKDOWN = """| Route | n | Flag |
| :--- | ---: | :---: |
| Alpha | 123 | WIDE |
| B | 7 | x |

- [x] Calibrate
- [ ] Review

Replace ~~obsolete~~ with [the spec](https://example.invalid/spec).

![latency graph](https://example.invalid/graph.png)

See <https://example.invalid/autolink> and https://example.invalid/bare.

[https://example.invalid/same](https://example.invalid/same)

Spacing break\x20\x20
Backslash break\\
Soft line
continues here.

9. Outer item
   - Inner bullet
     - Deep bullet
   - Inner sibling
10. Outer sibling
    - Align this bullet

> Outer quote
>
> > Inner quote
> >
> > - Quoted bullet
>
> Quote tail"""

VISIBLE = """┌───────┬─────┬──────┐
│ Route │   n │ Flag │
├───────┼─────┼──────┤
│ Alpha │ 123 │ WIDE │
├───────┼─────┼──────┤
│ B     │   7 │  x   │
└───────┴─────┴──────┘

• [✓] Calibrate
• [ ] Review

Replace obsolete with the spec https://example.invalid/spec.

Image: latency graph → https://example.invalid/graph.png

See https://example.invalid/autolink and https://example.invalid/bare.

https://example.invalid/same

Spacing break
Backslash break
Soft line continues here.

9. Outer item
   • Inner bullet
     • Deep bullet
   • Inner sibling
10. Outer sibling
    • Align this bullet

> Outer quote
>
> > Inner quote
> >
> > • Quoted bullet
>
> Quote tail"""

NARROW_TABLE = """| Name | Description |
|------|-------------|
| Alpha | Programmatic access to all platform features |
| Beta | Short note |"""

RECORDS = """Name: Alpha
Description:
  Programmatic
  access to all
  platform
  features
────────────────
Name: Beta
Description:
  Short note"""

SGR = rb"\x1b\[([0-9;:]*)m"
PALETTE = re.compile(rb"(?:^|[;:])(?:3[0-8]|4[0-8]|58|9[0-7]|10[0-7])(?:[;:]|$)")
EXTENDED_COLOR = re.compile(rb"(?:^|(?<=;))(?:38|48|58)(?::[0-9:]*|;2;\d+;\d+;\d+|;5;\d+)")


def visible_rows(text):
    # Ignore the empty lines used to reserve terminal space and invisible
    # trailing padding, but preserve interior blanks and leading indentation.
    return "\n".join(row.rstrip() for row in text.split("\n")).strip("\n")


class MarkdownStructures(unittest.TestCase):
    maxDiff = None

    def render(self, markdown, *, cols=80, no_color=False):
        env = {"NO_COLOR": "1"} if no_color else {}
        with Ask(turns=[[markdown]], tty=True, gap=0, cols=cols, rows=50, env=env) as s:
            self.assertEqual(s.finish(), 0, s.text)
            self.assertEqual(len(s.requests), 1, s.text)
            text, raw = s.text, s.stdout
        if no_color:
            colors = sorted({params for params in re.findall(SGR, raw) if PALETTE.search(params)})
            self.assertFalse(colors, f"NO_COLOR leaked palette SGR: {colors!r}")
        return raw, visible_rows(text)

    def assert_styled(self, raw, marker, *, attr=None, color=False):
        # Require SGR adjacent to the answer text, not just in the PTY setup.
        runs = re.findall(rb"((?:\x1b\[[0-9;:]*m)+)" + re.escape(marker.encode()), raw)
        for run in runs:
            params = re.findall(SGR, run)
            attrs = {p for sgr in params for p in EXTENDED_COLOR.sub(b"", sgr).split(b";")}
            if (attr is None or attr in attrs) and (not color or any(map(PALETTE.search, params))):
                return
        self.fail(f"{marker!r} missing SGR attribute {attr!r} or requested color: {runs!r}")

    def test_color_structures(self):
        raw, text = self.render(MARKDOWN)
        self.assertMultiLineEqual(text, VISIBLE)
        self.assert_styled(raw, "┌", color=True)
        self.assert_styled(raw, "Route", attr=b"1", color=True)
        self.assert_styled(raw, "obsolete", attr=b"9")
        self.assert_styled(raw, "Image:", color=True)
        for slug in ("spec", "autolink", "bare", "same"):
            self.assert_styled(raw, f"https://example.invalid/{slug}", attr=b"4", color=True)

    def test_no_color_structures(self):
        _, text = self.render(MARKDOWN, no_color=True)
        self.assertMultiLineEqual(text, VISIBLE)

    def test_cramped_table_preserves_records(self):
        _, text = self.render(NARROW_TABLE, cols=16)
        self.assertMultiLineEqual(text, RECORDS)


if __name__ == "__main__":
    # The shared Ask driver reads the binary path directly from sys.argv[1].
    unittest.main(argv=sys.argv[:1])

#!/usr/bin/env python3
"""Check Ask URL display in a PTY: python3 -B tests/render/test_markdown_urls.py ./term-llm."""

import unittest

from ask_driver import Ask


COLS = 100
CASES = {
    "inline": (
        r'''[Inline](https://example.invalid/a(b\)c)/d?x=&amp;y "Inline title")

[Angle](<https://example.invalid/a\>b?x=&#38;y> 'Angle title')

![Picture](<https://example.invalid/p\>x?q=&amp;>)''',
        r'''Inline https://example.invalid/a(b\)c)/d?x=&amp;y

Angle https://example.invalid/a\>b?x=&#38;y

Image: Picture → https://example.invalid/p\>x?q=&amp;''',
    ),
    "reference": (
        r'''[Full][ MIXED   Key ]

[Collapsed][]

[Shortcut]

![Preview][mixed key]

[ MIXED Key ]: <https://example.invalid/ref\>x?q=&ouml;> "Reference title"
[Collapsed]: /left\(right\)?q=&amp;amp;
[Shortcut]: /paren(a\)b)/tail "Shortcut title"
[mixed key]: /duplicate-definition''',
        r'''Full https://example.invalid/ref\>x?q=&ouml;

Collapsed /left\(right\)?q=&amp;amp;

Shortcut /paren(a\)b)/tail

Image: Preview → https://example.invalid/ref\>x?q=&ouml;''',
    ),
    "entities_and_duplicate_suppression": (
        '''[https://example.invalid/same?a=1&amp;amp;b=2](https://example.invalid/same?a=1&amp;b=2)

[Text &amp;amp; stays](https://example.invalid/entity?value=&amp;amp;)

[https://example.invalid/plain](https://example.invalid/plain)''',
        '''https://example.invalid/same?a=1&amp;b=2

Text &amp; stays https://example.invalid/entity?value=&amp;amp;

https://example.invalid/plain''',
    ),
}


class EdgeURLs(unittest.TestCase):
    def test_visible_urls(self):
        for name, (markdown, expected) in CASES.items():
            with self.subTest(case=name):
                # One delta avoids including intermediate streaming repaints.
                with Ask(turns=[[markdown]], tty=True, gap=0, cols=COLS) as s:
                    self.assertEqual(s.finish(), 0, s.text)
                    self.assertEqual(len(s.requests), 1)
                    self.assertIs(s.requests[0].get("stream"), True)
                    visible = "\n".join(row.rstrip(" ") for row in s.text.split("\n"))
                    self.assertMultiLineEqual(visible.strip("\n"), expected)


if __name__ == "__main__":
    unittest.main(argv=[__file__])

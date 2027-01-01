#!/usr/bin/env python3
"""Check Ask Markdown spacing: python3 -B tests/render/test_markdown_spacing.py ./term-llm."""

import sys
import unittest

from ask_driver import Ask


COLS = 80
MARKDOWN = (
    'Literal *café\tsnow* and prose\tend.\n\n'
    'Decimal *café&#9;snow* and hex&#x09;end.\n\n'
    '&#9;Leading tab and named&Tab;end.\n\n'
    'Literal Unicode **A\u00a0B\u2002C\u2003D\u202fE\u3000F** end.\n\n'
    'Decoded Unicode **A&nbsp;B&ensp;C&emsp;D&#8239;E&#x3000;F** end.\n\n'
    'Across *A*\u2003*B*&nbsp;*C* and repeated A  B\u00a0\u00a0C.'
)
# Go replaces literal source tabs with two ASCII spaces before parsing.
# Tabs introduced by entities and non-ASCII inline spacers survive rendering.
EXPECTED = (
    'Literal café  snow and prose  end.\n\n'
    'Decimal café\tsnow and hex\tend.\n\n'
    '\tLeading tab and named\tend.\n\n'
    'Literal Unicode A\u00a0B\u2002C\u2003D\u202fE\u3000F end.\n\n'
    'Decoded Unicode A\u00a0B\u2002C\u2003D\u202fE\u3000F end.\n\n'
    'Across A\u2003B\u00a0C and repeated A  B\u00a0\u00a0C.'
)


class MarkdownSpacing(unittest.TestCase):
    maxDiff = None

    def test_inline_spacing(self):
        for no_color in (False, True):
            with self.subTest(no_color=no_color):
                env = {'NO_COLOR': '1'} if no_color else {}
                # One delta and rows well inside the viewport avoid partial
                # frames and wrapping. Assert emitted tabs, not tab-stop cells.
                with Ask(turns=[[MARKDOWN]], tty=True, cols=COLS, gap=0, env=env) as s:
                    self.assertEqual(s.finish(), 0, s.text)
                    self.assertEqual(len(s.requests), 1)
                    self.assertIs(s.requests[0].get('stream'), True)
                    self.assertEqual(s.text.rstrip('\n'), EXPECTED)


if __name__ == '__main__':
    unittest.main(argv=[sys.argv[0]])

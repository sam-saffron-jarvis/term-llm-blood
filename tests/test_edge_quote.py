#!/usr/bin/env python3
"""Compare narrow PTY tables with Go: python3 -B tests/test_edge_quote.py CLI [GO_RENDER]."""

import json
import sys
from pathlib import Path
from textwrap import indent
import unittest

from ask_driver import Ask

sys.path.insert(0, str(Path(__file__).resolve().parent / 'render'))
from measure import plain, render


TABLE = '''| Route | Delay |
| :---- | ----: |
| **North ridge** | `19 ms` |
| South pier | 2 ms |'''

CASES = {
    'plain': TABLE,
    'quote': '> Survey notes\n>\n' + indent(TABLE, '> ') + '\n>\n> End notes.',
    'nested': (
        '> Survey notes\n>\n> > Inner notes\n> >\n'
        + indent(TABLE, '> > ')
        + '\n> >\n> > Inner end.\n>\n> End notes.'
    ),
}
WIDTHS = (20, 24)
GOLDEN = Path(__file__).with_name('render') / 'quoted-tables.json'


class QuoteTableParity(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        cls.inputs = [(name, width) for name in CASES for width in WIDTHS]
        cls.expected = render(
            sys.argv[2],
            [dict(text=CASES[name], width=width) for name, width in cls.inputs],
        ) if len(sys.argv) > 2 else json.loads(GOLDEN.read_text(encoding='utf-8'))

    def test_narrow_table_layout(self):
        self.assertEqual(len(self.expected), len(self.inputs))
        for (name, width), raw_expected in zip(self.inputs, self.expected):
            with self.subTest(case=name, width=width):
                expected = plain(raw_expected)
                # These fixtures are meant to exercise both layouts: the
                # quote indentation removes enough room to force records at 20.
                if width == min(WIDTHS) and name != 'plain':
                    self.assertIn('Route:', expected)
                    self.assertNotIn('┌', expected)
                else:
                    self.assertIn('┌', expected)
                with Ask(turns=[[CASES[name]]], tty=True, cols=width, rows=50, gap=0) as s:
                    self.assertEqual(s.finish(), 0, s.text)
                    self.assertEqual(len(s.requests), 1, s.text)
                    actual = plain(s.text)
                # Fixture glyphs (including box drawing) are single-column.
                self.assertTrue(all(len(row) <= width for row in actual.splitlines()), actual)
                self.assertMultiLineEqual(actual, expected)


if __name__ == '__main__':
    unittest.main(argv=sys.argv[:1])

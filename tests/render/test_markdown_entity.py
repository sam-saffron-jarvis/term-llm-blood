#!/usr/bin/env python3
"""Run with python3 -B tests/render/test_markdown_entity.py ./term-llm."""

import sys
import unittest

from ask_driver import Ask
from test_markdown_boundaries import answer_on_screen


class ProseEntities(unittest.TestCase):
    def render(self, markdown):
        # Send one delta so entity and backslash processing happens on the
        # whole answer, not on intentionally incomplete preview fragments.
        with Ask(turns=[[markdown]], tty=True, gap=0, cols=100,
                 env={'NO_COLOR': '1'}) as s:
            self.assertEqual(s.finish(), 0, (s.stdout, s.stderr))
            self.assertEqual(s.stderr, b'')
            self.assertEqual(len(s.requests), 1)
            self.assertIs(s.requests[0].get('stream'), True)
            return s.stdout

    def test_prose_decodes_once_after_backslash_escapes(self):
        markdown = '\n\n'.join((
            'Named: &copy &nbsp gap &notit; &CounterClockwiseContourIntegral; &unknown;.',
            'Numeric: &#169 &#x96EA &#X1F642; &#128; &#0; &#xD800; &#1114112; &#x;.',
            r'Escapes: \* \_ \&ouml; \&#169; \q \\.',
            'Once: &amp;copy; &#38;#169; &amp;#27; &amp;amp;.',
            r'Inline: **&copy \&ouml;** then *&amp;#27;*.',
        ))
        expected = '\n\n'.join((
            'Named: © \u00a0 gap ¬it; ∳ &unknown;.',
            'Numeric: © 雪 🙂 € � � � �.',
            r'Escapes: * _ ö © \q ' + '\\.',
            'Once: &copy; &#169; &#27; &amp;.',
            'Inline: © ö then &#27;.',
        ))
        self.assertMultiLineEqual(answer_on_screen(self.render(markdown)), expected)

    def test_decoded_controls_are_safe_in_every_frame(self):
        raw = self.render(
            'Controls: A&#27;&#93;0;entity-title-probe&#7;B&#27&#91;2JC&#x8;D&#127;E&#129;F.\n\n'
            'Color: A&#27;&#91;31mB. C1: A&#x9d;&#48;;hidden-c1&#7;B.'
        )
        # Screen replay checks bare control bytes, but legitimately interprets
        # CSI (including SGR). Reject the injected CSI on the wire as well.
        for forbidden in (b'\x1b]0;', b'entity-title-probe', b'\x1b[2J',
                          b'\x1b[31m', b'hidden-c1'):
            self.assertNotIn(forbidden, raw)
        self.assertMultiLineEqual(answer_on_screen(raw),
                                  'Controls: ABCDEF.\n\nColor: AB. C1: AB.')


if __name__ == '__main__':
    unittest.main(argv=sys.argv[:1])

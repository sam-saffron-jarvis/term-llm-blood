#!/usr/bin/env python3
"""Which proxy.providers and proxy.direct settings send ChatGPT through the proxy.

Run with python3 -B tests/providers/test_chatgpt_proxy_selection.py ./term-llm.
"""

import re
import sys
import unittest

from chatgpt_driver import GPT


def select(gpt, lines):
    """Replace the fixture's provider selection with the given YAML lines."""
    text = gpt.config.read_text()
    changed, count = re.subn(r'^  providers:.*\n(?:   +.*\n|  - .*\n)*', ''.join(f'  {line}\n' for line in lines),
                             text, count=1, flags=re.M)
    assert count == 1, text
    gpt.config.write_text(changed)


class ProxySelection(unittest.TestCase):
    def test_selected(self):
        for lines in ([], ['direct: [other]'], ['direct: []'], ['providers: [other, chatgpt]']):
            with self.subTest(lines=lines), GPT() as g:
                select(g, lines)
                result = g.run('ask', 'hello')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(b'HELLO-GPT', result.stdout)
                self.assertEqual((g.gets, len(g.requests)), (1, 1))

    def test_not_selected_sends_nothing(self):
        for lines in (['providers: []'], ['providers: [other]'], ['direct: [chatgpt]']):
            with self.subTest(lines=lines), GPT() as g:
                select(g, lines)
                result = g.run('ask', 'hello')
                self.assertGreater(result.returncode, 0)
                self.assertEqual(result.stdout, b'')
                self.assertIn(b'proxy', result.stderr)
                self.assertNotIn(g.token.encode(), result.stderr)
                self.assertEqual((g.gets, len(g.requests)), (0, 0))


if __name__ == '__main__':
    if len(sys.argv) < 2:
        sys.exit(f'usage: {sys.argv[0]} ./term-llm [unittest options]')
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])

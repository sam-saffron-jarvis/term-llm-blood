#!/usr/bin/env python3
"""GPT no-auth failures: python3 -B tests/providers/test_chatgpt_noauth.py ./term-llm."""

import sys
import unittest

from chatgpt_driver import GPT


def edit_proxy(config, *, drop_token=False, select_chatgpt=True):
    """Rewrite only the proxy block of the synthetic fixture config."""
    lines = config.read_text().splitlines()
    out = []
    in_proxy = False
    skip_indent = None
    for line in lines:
        stripped = line.strip()
        indent = len(line) - len(line.lstrip())
        if stripped and not stripped.startswith("#") and indent == 0:
            in_proxy = stripped == "proxy:"
            skip_indent = None
        if in_proxy and indent > 0:
            if skip_indent is not None:
                if indent > skip_indent:
                    continue
                skip_indent = None
            if stripped.startswith("token:") and drop_token:
                continue
            if stripped.startswith("providers:") and not select_chatgpt:
                out.append(" " * indent + "providers: [other]")
                skip_indent = indent
                continue
        out.append(line)
    config.write_text("\n".join(out) + "\n")


class GPTNoAuth(unittest.TestCase):
    def assert_rejected_before_post(self, name, *, drop_token=False, select_chatgpt=True):
        with self.subTest(case=name), GPT() as g:
            edit_proxy(g.config, drop_token=drop_token, select_chatgpt=select_chatgpt)
            result = g.run("ask", "hello")
            diagnostics = result.stdout + result.stderr
            self.assertEqual(len(g.requests), 0, "rejected request must not POST")
            self.assertNotEqual(result.returncode, 0, "expected a CLI error")
            self.assertGreater(result.returncode, 0, "expected a CLI error, not a signal")
            self.assertFalse(bool(result.stdout), "failure wrote to stdout")
            self.assertTrue(bool(result.stderr.strip()), "missing error diagnostic")
            self.assertNotIn(g.token.encode(), diagnostics, "fixture credential leaked")

    def test_missing_token_fails_before_post(self):
        self.assert_rejected_before_post("missing token", drop_token=True)

    def test_proxy_not_selected_fails_before_post(self):
        self.assert_rejected_before_post("proxy not selected", select_chatgpt=False)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(f"usage: {sys.argv[0]} ./term-llm [unittest options]")
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])

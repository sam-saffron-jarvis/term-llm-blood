#!/usr/bin/env python3
"""ChatGPT ask wire contract: python3 -B tests/providers/test_chatgpt_ask.py ./term-llm."""

import json
import sys
import unittest

from chatgpt_driver import GPT


PROMPT = "Summarize the synthetic latency report."


def _texts(node):
    """Yield every string value in a decoded JSON document."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from _texts(value)
    elif isinstance(node, list):
        for value in node:
            yield from _texts(value)


class GPTAskWire(unittest.TestCase):
    def test_default_ask_sends_responses_wire_fields(self):
        with GPT() as g:
            result = g.run("ask", PROMPT)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(b"HELLO-GPT", result.stdout)

            self.assertGreaterEqual(g.gets, 1, "ask must discover proxy providers first")
            self.assertEqual(len(g.requests), 1, "ask must POST exactly one turn")
            body = g.requests[0]

            # gpt-6.2-sol-medium splits into the wire model and reasoning effort.
            self.assertEqual(body.get("model"), "gpt-6.2-sol")
            reasoning = body.get("reasoning")
            self.assertIsInstance(reasoning, dict, "missing reasoning object")
            self.assertEqual(reasoning.get("effort"), "medium")

            self.assertNotIn("instructions", body, "system text belongs in input")
            self.assertIn("input", body, "missing input field")
            self.assertIsInstance(body["input"], list)
            self.assertTrue(body["input"], "input must contain the user prompt")
            self.assertTrue(
                any(PROMPT in text for text in _texts(body["input"])),
                f"user prompt missing from input: {body['input']!r}",
            )
            self.assertEqual(body.get("tools", []), [], "no tools enabled")
            self.assertIs(body.get("stream"), True, "stream must be boolean true")
            self.assertIs(body.get("store"), False, "store must be boolean false")

            # Provider credentials and local config paths stay out of the wire
            # body, stdout, and stderr.
            diagnostics = result.stdout + result.stderr
            token = g.token.encode()
            config_path = str(g.config).encode()
            self.assertNotIn(token, diagnostics, "fixture credential leaked")
            self.assertNotIn(config_path, diagnostics, "config path leaked")
            wire = json.dumps(g.requests, ensure_ascii=False)
            self.assertNotIn(g.token, wire, "fixture credential leaked into request")
            self.assertNotIn(str(g.config), wire, "config path leaked into request")

    def test_default_ask_failure_is_redacted(self):
        with GPT() as g:
            g.status = 401
            g.turns = ["HELLO-GPT"] * 2
            result = g.run("ask", PROMPT)
            self.assertNotEqual(result.returncode, 0, "expected a CLI error")
            self.assertGreater(result.returncode, 0, "expected a CLI error, not a signal")
            self.assertFalse(bool(result.stdout), "failure wrote to stdout")
            diagnostics = result.stdout + result.stderr
            self.assertTrue(bool(diagnostics.strip()), "missing error diagnostic")
            self.assertNotIn(g.token.encode(), diagnostics, "fixture credential leaked")
            self.assertNotIn(str(g.config).encode(), diagnostics, "config path leaked")
            # Go authenticates once more on 401; nothing else is sent or tried.
            self.assertEqual(len(g.requests), 2, "failed ask must not retry beyond re-auth or fall back")
            self.assertNotIn(g.token, json.dumps(g.requests, ensure_ascii=False))


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(f"usage: {sys.argv[0]} ./term-llm [unittest options]")
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])

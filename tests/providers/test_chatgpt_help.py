#!/usr/bin/env python3
"""ChatGPT help visibility checks: python3 -B tests/providers/test_chatgpt_help.py ./term-llm [-v].

Help for ask, chat, and exec must advertise the delegated ChatGPT provider
without loading configuration or making any proxy/network requests.
"""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

from chatgpt_driver import GPT


COMMANDS = ("ask", "chat", "exec")


class GptHelpTests(unittest.TestCase):
    def assert_help(self, proc, label: str) -> bytes:
        self.assertEqual(proc.returncode, 0, f"{label}: stderr={proc.stderr!r}")
        self.assertEqual(proc.stderr, b"", f"{label}: help wrote to stderr")
        self.assertTrue(proc.stdout, f"{label}: help wrote nothing to stdout")
        return proc.stdout

    def test_provider_override_visible_without_network(self) -> None:
        with GPT() as g:
            for topic in COMMANDS:
                for args in ((topic, "--help"), ("help", topic)):
                    with self.subTest(args=args):
                        proc = g.run(*args, stdin=b"", timeout=12)
                        text = self.assert_help(proc, repr(args))
                        self.assertIn(
                            b"--provider",
                            text.lower(),
                            f"{args!r} help does not describe provider selection:\n{text.decode('utf-8', 'replace')}",
                        )
            self.assertEqual(g.gets, 0, "help contacted the proxy discovery endpoint")
            self.assertEqual(g.requests, [], "help posted to the proxy")

    def test_chatgpt_help_does_not_read_selected_config(self) -> None:
        with GPT() as g:
            with tempfile.TemporaryDirectory(prefix="gpt-help-") as temp:
                root = Path(temp)
                broken = root / "broken.yaml"
                broken.write_text(
                    "exec:\n  suggestions: not-an-integer\n", encoding="utf-8"
                )
                missing = root / "missing.yaml"

                # Positive control: these configs really fail when a command loads them.
                control = g.run(
                    "--config", str(broken), "config", "show", stdin=b"", timeout=12
                )
                self.assertNotEqual(control.returncode, 0, control.stdout)

                prefixes = (
                    ("--config", str(broken)),
                    (f"--config={missing}",),
                )
                for topic in COMMANDS:
                    for prefix in prefixes:
                        args = (*prefix, topic, "--help")
                        with self.subTest(args=args):
                            proc = g.run(*args, stdin=b"", timeout=12)
                            text = self.assert_help(proc, repr(args))
                            self.assertIn(b"--provider", text.lower())

            self.assertEqual(g.gets, 0, "help contacted the proxy discovery endpoint")
            self.assertEqual(g.requests, [], "help posted to the proxy")


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm [unittest args...]")
    # Keep sys.argv[1] intact: chatgpt_driver resolves it as the executable.
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])

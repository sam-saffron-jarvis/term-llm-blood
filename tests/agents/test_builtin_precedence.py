#!/usr/bin/env python3
"""Exercise real agent registry precedence with local manifests and a loopback provider.

Run: python3 -B tests/agents/test_builtin_precedence.py /absolute/path/to/term-llm
"""

import json
import shutil
import sys
import unittest
from pathlib import Path

from chatgpt_driver import GPT


KEY = "developer"
MISSING = "developer-unknown-a09"
BUILTIN_PROMPT = "You are a developer agent"
PROVIDER = "chatgpt:gpt-6.2-sol-medium"
LABELS = ("A09 User Override", "A09 First Configured Override", "A09 Second Configured Override")
REPLY = "A09-LOCAL-REPLY"


def system_prompt(label):
    return f"Use only the synthetic instructions for {label}."


def install(root, label):
    bundle = root / KEY
    bundle.mkdir(parents=True)
    manifest = bundle / "agent.yaml"
    manifest.write_text(f"name: {label}\ndescription: Fixture for {label}\nagents_md: false\n",
                        encoding="utf-8")
    (bundle / "system.md").write_text(system_prompt(label) + "\n", encoding="utf-8")
    return manifest


class AgentPrecedence(unittest.TestCase):
    def test_named_resolution(self):
        with GPT() as fixture:
            home = fixture.root.resolve()
            for kind in ("DATA", "STATE", "CACHE"):
                fixture.env[f"XDG_{kind}_HOME"] = str(home / f".{kind.lower()}")
            user = Path(fixture.env["XDG_CONFIG_HOME"]) / "term-llm" / "agents"
            # Deliberately reverse lexical order: lookup follows configuration order.
            first, second = home / "z-first", home / "a-second"
            base_config = fixture.config.read_text(encoding="utf-8")
            fixture.turns = [REPLY, REPLY]

            def configure(use_builtin):
                paths = json.dumps([str(first), str(second)])
                fixture.config.write_text(
                    base_config + f"\nagents:\n  search_paths: {paths}\n"
                    f"  use_builtin: {str(use_builtin).lower()}\n",
                    encoding="utf-8",
                )

            def run(*args):
                return fixture.run(*args, timeout=4)

            def success(*args):
                result = run(*args)
                self.assertEqual(result.returncode, 0, result)
                return result.stdout.decode("utf-8")

            def ask_args(key):
                return ("ask", "-p", PROVIDER, "--tools=none", "--skills=none",
                        f"@{key}", "A09 precedence smoke test")

            def shown(source, label):
                text = success("agents", "show", KEY)
                self.assertIn(f"Source: {source}", text)
                self.assertIn(system_prompt(label), text)
                self.assertNotIn(BUILTIN_PROMPT, text)
                for other in set(LABELS) - {label}:
                    self.assertNotIn(other, text)

            def ask_with(label):
                before = len(fixture.requests)
                self.assertIn(REPLY, success(*ask_args(KEY)))
                self.assertEqual(len(fixture.requests), before + 1)
                request = json.dumps(fixture.requests[-1])
                self.assertIn(system_prompt(label), request)
                self.assertNotIn(BUILTIN_PROMPT, request)
                for other in set(LABELS) - {label}:
                    self.assertNotIn(system_prompt(other), request)

            def rejected(key, diagnostic):
                traffic = (fixture.gets, len(fixture.headers), len(fixture.requests))
                for args in (("agents", "show", key), ask_args(key)):
                    result = run(*args)
                    self.assertNotEqual(result.returncode, 0, result)
                    self.assertIn(diagnostic, result.stderr.lower(), result)
                    self.assertEqual((fixture.gets, len(fixture.headers), len(fixture.requests)),
                                     traffic, result)

            configure(True)
            self.assertIn("Source: builtin", success("agents", "show", KEY))
            rejected(MISSING, b"agent not found")

            top, early, late = [install(root, label)
                                for root, label in zip((user, first, second), LABELS)]
            shown("user", LABELS[0])
            self.assertNotIn(KEY, success("agents", "--builtin"))
            listing = success("agents")
            self.assertIn(LABELS[0], listing)
            self.assertNotIn(LABELS[1], listing)
            self.assertNotIn(LABELS[2], listing)
            ask_with(LABELS[0])

            # A present but broken manifest is not permission to use a lower priority.
            top.write_text("name: [malformed\n", encoding="utf-8")
            rejected(KEY, b"yaml")
            shutil.rmtree(top.parent)

            shown("search-path", LABELS[1])
            ask_with(LABELS[1])
            early.write_text("name: [malformed\n", encoding="utf-8")
            rejected(KEY, b"yaml")
            shutil.rmtree(early.parent)
            shown("search-path", LABELS[2])

            configure(False)
            self.assertNotIn(KEY, success("agents", "--builtin"))
            shown("search-path", LABELS[2])
            shutil.rmtree(late.parent)
            rejected(KEY, b"agent not found")

            # Turning built-ins back on restores the same exact key.
            configure(True)
            self.assertIn("Source: builtin", success("agents", "show", KEY))


if __name__ == "__main__":
    if len(sys.argv) < 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm [unittest options]")
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])

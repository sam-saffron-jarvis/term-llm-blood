#!/usr/bin/env python3
"""Blood embed config boundary: python3 -B tests/embed/test_embed_config.py ./term-llm."""

from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest


SELECTOR = "fixture:inline-override"
MODEL = "0012"  # The Go setting is a string, even when YAML looks numeric.
TOKEN = "synthetic-embed-token-a46"
HEADER = "synthetic-embed-header-a46"
ENDPOINT_PATH = "synthetic-embed-path-a46"
LEGACY = """\
default_provider: ollama
providers:
  ollama:
    model: chat-model:tag
exec:
  suggestions: 7
ask:
  instructions: Synthetic non-embed settings.
"""
BINARY = None


class EmbedConfigTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="blood-a46-config-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = {}
        for key in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
                    "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR"):
            path = self.root / key.lower()
            path.mkdir(mode=0o700)
            self.env[key] = str(path)
        self.config = Path(self.env["XDG_CONFIG_HOME"]) / "term-llm" / "config.yaml"
        self.config.parent.mkdir()
        self.env["TERM_LLM_CONFIG"] = str(self.config)

        # A connect alone violates config inspection. Keep a listening socket
        # with a kernel-assigned port so there is no bind race or server thread.
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.addCleanup(self.listener.close)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen()
        self.listener.setblocking(False)
        port = self.listener.getsockname()[1]
        self.endpoint = f"http://127.0.0.1:{port}/{ENDPOINT_PATH}"

    def write_config(self, text):
        self.config.write_text(text, encoding="utf-8")

    def profile(self):
        return f"""\
embed:
  provider: {SELECTOR}
  providers:
    fixture:
      type: openai_compatible
      base_url: {self.endpoint}
      model: {MODEL}
      api_key: {TOKEN}
"""

    def cli(self, *args):
        try:
            return subprocess.run(
                [str(BINARY), *args], cwd=self.root, env=self.env,
                stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                timeout=5,
            )
        finally:
            try:
                connected, _ = self.listener.accept()
            except BlockingIOError:
                pass
            else:
                connected.close()
                self.fail(f"{args!r} unexpectedly connected to the embed endpoint")

    def assert_redacted(self, result):
        output = result.stdout + result.stderr
        for value in (TOKEN, HEADER, ENDPOINT_PATH):
            self.assertNotIn(value, output)

    def assert_success(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assert_redacted(result)

    def assert_rejected(self, result):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(result.stdout, "")
        self.assertTrue(result.stderr.strip(), "expected a configuration diagnostic")
        self.assert_redacted(result)

    def test_narrow_get_and_redacted_show_keep_non_embed_output(self):
        self.write_config(LEGACY)
        previous = self.cli("config", "show")
        self.assert_success(previous)
        self.assertIn('model: "chat-model:tag"', previous.stdout)
        self.assertIn("suggestions: 7", previous.stdout)
        self.assertIn('instructions: "Synthetic non-embed settings."', previous.stdout)

        document = LEGACY + self.profile() + f"      headers: {{X-Private: {HEADER}}}\n"
        self.write_config(document)
        for key, value in (("embed.provider", SELECTOR),
                           ("embed.providers.fixture.model", MODEL),
                           ("default_provider", "ollama")):
            with self.subTest(key=key):
                result = self.cli("config", "get", key)
                self.assert_success(result)
                self.assertEqual(result.stdout, value + "\n")

        for key in ("embed", "embed.providers.fixture", "embed.providers.fixture.api_key",
                    "embed.providers.fixture.headers", "embed.providers.fixture.headers.X-Private",
                    "embed.providers.fixture.base_url", "embed.providers.missing-marker.model"):
            with self.subTest(key=key):
                result = self.cli("config", "get", key)
                self.assert_rejected(result)
                if key.startswith("embed."):
                    self.assertNotIn(key, result.stderr)

        result = self.cli("config", "show")
        self.assert_success(result)
        self.assertTrue(result.stdout.startswith(previous.stdout), result.stdout)
        embed = result.stdout[len(previous.stdout):]
        if embed:  # The contract permits unchanged show if one-read projection is unavailable.
            self.assertTrue(embed.startswith("embed:\n"), embed)
            self.assertIn(f'provider: "{SELECTOR}"', embed)
            self.assertIn(f'model: "{MODEL}"', embed)
            for key in ("type:", "api_key:", "base_url:", "headers:", "X-Private"):
                self.assertNotIn(key, embed)
        implicit = self.cli("config")
        self.assert_success(implicit)
        self.assertEqual(implicit.stdout, result.stdout)

        unknown_key = "synthetic_unknown_field_a46"
        unknown_value = "synthetic-unknown-value-a46"
        self.write_config(document + f"{unknown_key}: {unknown_value}\n")
        result = self.cli("config", "get", unknown_key)
        self.assert_rejected(result)
        self.assertNotIn(unknown_key, result.stderr)
        self.assertNotIn(unknown_value, result.stderr)

    def test_duplicates_aliases_and_merges_fail_closed(self):
        valid = self.profile()
        aliased = valid.replace("fixture:\n", "fixture: &alias\n")
        cases = {
            "duplicate embed map": valid + "embed: {provider: fixture}\n",
            "duplicate normalized provider name": valid + f"    FIXTURE: {{model: {MODEL}}}\n",
            "duplicate normalized model key": valid + "      MODEL: synthetic-conflict\n",
            "alias provider mapping": aliased + "    other: *alias\n",
            "alias model value": valid.replace(
                f"model: {MODEL}", "model: *alias"
            ).replace("type: openai_compatible", "type: &alias openai_compatible"),
            "merge provider mapping": aliased + "    other: {<<: *alias}\n",
        }
        for case, document in cases.items():
            with self.subTest(case=case):
                self.write_config(document)
                self.assert_rejected(self.cli("config", "get", "embed.providers.fixture.model"))
                self.assert_rejected(self.cli("embed", "synthetic input"))

    def test_help_and_example_ignore_missing_and_malformed_explicit_config(self):
        example = self.cli("config", "example")
        self.assert_success(example)
        self.assertIn("default_provider:", example.stdout)
        self.assertIn("providers:", example.stdout)
        self.assertFalse(self.config.exists())
        for case in ("missing", "malformed"):
            with self.subTest(case=case):
                if case == "malformed":
                    self.write_config(f"embed: [{TOKEN}\n")
                for args in (("help", "embed"), ("embed", "--help")):
                    result = self.cli("--config", str(self.config), *args)
                    self.assert_success(result)
                    self.assertIn("term-llm embed", result.stdout)
                    self.assertIn("--dimensions", result.stdout)
                result = self.cli("--config", str(self.config), "config", "example")
                self.assert_success(result)
                self.assertEqual(result.stdout, example.stdout)
                self.assertEqual(self.config.exists(), case == "malformed")


if __name__ == "__main__":
    BINARY = Path(sys.argv.pop(1)).resolve()
    unittest.main()

#!/usr/bin/env python3
"""Hermetic config and ask-wire tests: python3 -B tests/config/test_config.py ./term-llm."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from test_ask import assistant_text_response, mock_openai_server


BINARY = None
PROMPT = "synthetic config check"
REPLY = "synthetic config reply"


class ConfigTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="blood-config-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.xdg = self.root / "xdg"
        self.home.mkdir()
        self.xdg.mkdir()
        self.home_config = self.home / ".config/term-llm/config.yaml"
        self.xdg_config = self.xdg / "term-llm/config.yaml"
        self.env = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.xdg),
            "PATH": "/usr/bin:/bin",
            "TMPDIR": str(self.root),
        }

    def cli(self, *args, env=None):
        return subprocess.run(
            [str(BINARY), *args], cwd=self.root,
            env=self.env if env is None else env, stdin=subprocess.DEVNULL,
            capture_output=True, encoding="utf-8", timeout=8,
        )

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))

    def config(self, path, model, base_url, suggestions=5, provider="ollama"):
        self.write(path, f"""\
default_provider: {provider}
providers:
  ollama:
    model: {model}
    base_url: {base_url}
exec:
  suggestions: {suggestions}
""")

    def show(self, *root_flags, env=None):
        result = self.cli(*root_flags, "config", "show", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertTrue(result.stdout.strip())
        return result.stdout

    def assert_failure(self, result):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(result.stdout, "")
        self.assertTrue(result.stderr.strip(), "missing configuration diagnostic")

    def assert_ask(self, server, model, *, root_flags=(), ask_flags=(), env=None,
                   instructions=None):
        seen = len(server.requests)
        result = self.cli(*root_flags, "ask", *ask_flags, PROMPT, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        # Go plain-text ask commits the reply and a final spacer on Done.
        self.assertEqual(result.stdout, REPLY + "\n\n")
        self.assertEqual(result.stderr, "")
        self.assertEqual(server.errors, [])
        self.assertEqual(len(server.requests), seen + 1)
        request = server.requests[-1]
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.path, "/v1/chat/completions")
        self.assertNotIn("authorization", request.headers)
        self.assertIsNone(request.json_error)
        self.assertEqual(request.json_body["model"], model)
        messages = request.json_body["messages"]
        self.assertTrue(any(m["role"] == "user" and PROMPT in m["content"] for m in messages))
        if instructions is not None:
            system = "\n".join(m["content"] for m in messages if m["role"] == "system")
            self.assertIn(instructions, system)

    def mock(self):
        return mock_openai_server(lambda _index, _request: (200, assistant_text_response(REPLY)))

    def test_missing_auto_discovered_file_uses_defaults(self):
        output = self.show()
        self.assertIn("qwen3.8:27b-instruct", output)
        self.assertIn("http://127.0.0.1:11434/v1", output)
        self.assertRegex(output, r"(?m)^ +suggestions: *3 *$")
        self.assertFalse(self.xdg_config.exists())
        self.assertFalse(self.home_config.exists())

    def test_xdg_config_precedes_home_and_unset_xdg_uses_home(self):
        home_env = self.env.copy()
        del home_env["XDG_CONFIG_HOME"]
        with self.mock() as server:
            self.config(self.home_config, "home-model:tag", server.base_url)
            self.config(self.xdg_config, "xdg-model:tag", server.base_url, suggestions=7)
            xdg = self.show()
            self.assertIn("xdg-model:tag", xdg)
            self.assertNotIn("home-model:tag", xdg)
            self.assertRegex(xdg, r"(?m)^ +suggestions: *7 *$")
            self.assertIn("home-model:tag", self.show(env=home_env))
            self.assert_ask(server, "xdg-model:tag")
            self.assert_ask(server, "home-model:tag", env=home_env)
            self.xdg_config.unlink()
            self.assertNotIn("home-model:tag", self.show())

    def test_config_path_flag_precedes_env_path_then_auto_discovery(self):
        env_path = self.root / "from environment.yaml"
        flag_path = self.root / "from flag.yaml"
        env = dict(self.env, TERM_LLM_CONFIG=str(env_path))
        with self.mock() as server:
            self.config(self.xdg_config, "auto-model:tag", server.base_url)
            self.config(env_path, "env-path-model:tag", server.base_url)
            self.config(flag_path, "flag-path-model:tag", server.base_url)
            self.assertIn("auto-model:tag", self.show())
            self.assertIn("env-path-model:tag", self.show(env=env))
            self.assert_ask(server, "env-path-model:tag", env=env)
            for flags in (("--config", str(flag_path)), (f"--config={flag_path}",)):
                with self.subTest(flags=flags):
                    self.assertIn("flag-path-model:tag", self.show(*flags, env=env))
                    self.assert_ask(server, "flag-path-model:tag", root_flags=flags, env=env)

    def test_environment_overrides_file_and_cli_provider_overrides_model(self):
        with self.mock() as file_server, self.mock() as override_server:
            self.config(self.xdg_config, "file-model:tag", file_server.base_url,
                        provider="ollama:inline-model:tag")
            self.assertIn(file_server.base_url, self.show())
            self.assert_ask(file_server, "inline-model:tag")
            bare_url = f"http://127.0.0.1:{override_server.port}"
            env = dict(self.env, BLOOD_MODEL="env-model:tag", BLOOD_BASE_URL=bare_url)
            output = self.show(env=env)
            self.assertIn(override_server.base_url, output)
            self.assertIn("env-model:tag", output)
            self.assertNotIn(file_server.base_url, output)
            self.assertNotIn("file-model:tag", output)
            self.assertNotIn("inline-model:tag", output)
            self.assert_ask(override_server, "env-model:tag", env=env)
            self.assert_ask(override_server, "cli-model:tag", env=env,
                            ask_flags=("--provider", "ollama:cli-model:tag"))
            self.assertEqual(len(file_server.requests), 1, "must not contact the superseded endpoint")

    def test_yaml_quotes_comments_and_unknown_sections_round_trip(self):
        instructions = 'Say "config # once": $HOME.'
        with self.mock() as server:
            yaml = rf'''# Synthetic file, including keys outside the supported subset.
unknown:
  providers:
    ollama:
      model: synthetic-ignored-value
  exec:
    suggestions: 19
default_provider: "ollama"
providers:
  ollama:
    model: 'fixture:quoted' # outside the scalar
    base_url: "http://127.0.0.1:{server.port}"
    unknown_key: synthetic-ignored-value
exec:
  suggestions: 6
  instructions: 'Keep it''s literal # hash: colon.'
ask:
  instructions: "Say \"config # once\": $HOME." # not part of the prompt
'''
            self.write(self.xdg_config, yaml.replace("\n", "\r\n"))
            shown = self.show()
            self.assertIn("fixture:quoted", shown)
            self.assertIn(server.base_url, shown)
            self.assertIn("literal # hash: colon.", shown)
            self.assertRegex(shown, r"(?m)^ +suggestions: *6 *$")
            self.assertNotIn("synthetic-ignored-value", shown)
            self.assertNotIn("not part of the prompt", shown)
            self.assert_ask(server, "fixture:quoted", instructions=instructions)

            round_trip = self.root / "shown.yaml"
            self.write(round_trip, shown)
            flags = ("--config", str(round_trip))
            self.assertEqual(self.show(*flags), shown)
            self.assert_ask(server, "fixture:quoted", root_flags=flags, instructions=instructions)

    def test_missing_explicit_path_never_falls_back(self):
        self.config(self.xdg_config, "discoverable:tag", "http://127.0.0.1:11434/v1")
        missing = self.root / "missing.yaml"
        for flags, env in (
            (("--config", str(missing)), self.env),
            ((), dict(self.env, TERM_LLM_CONFIG=str(missing))),
        ):
            with self.subTest(flags=flags):
                self.assert_failure(self.cli(*flags, "config", "show", env=env))
        self.assertFalse(missing.exists())

    def test_malformed_discovered_config_fails_before_ask_without_leaking_values(self):
        marker = "synthetic-value-must-not-leak"
        cases = {
            "unterminated quote": f'providers:\n  ollama:\n    model: "{marker}\n',
            "duplicate key": f"exec:\n  instructions: first\n  instructions: {marker}\n",
            "noninteger suggestions": f"exec:\n  suggestions: {marker}\n",
            "suggestions below range": "exec:\n  suggestions: 0\n",
            "suggestions above range": "exec:\n  suggestions: 21\n",
        }
        with self.mock() as server:
            env = dict(self.env, BLOOD_BASE_URL=server.base_url)
            for name, yaml in cases.items():
                with self.subTest(case=name):
                    self.write(self.xdg_config, yaml)
                    for args in (("config", "show"), ("ask", PROMPT)):
                        result = self.cli(*args, env=env)
                        self.assert_failure(result)
                        self.assertNotIn(marker, result.stderr)
            self.assertEqual(server.requests, [])


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm [unittest args...]")
    BINARY = Path(sys.argv.pop(1)).resolve()
    if not BINARY.is_file() or not os.access(BINARY, os.X_OK):
        sys.exit(f"Not an executable file: {BINARY}")
    unittest.main()

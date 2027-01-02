#!/usr/bin/env python3
"""Offline dispatch checks: python3 -B tests/cli/test_help.py ./term-llm [-v]."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


BINARY = None
TIMEOUT = 5
HELP_TOPICS = {
    "ask": (b"--tools", b"read_file", b"--max-turns"),
    "exec": (b"--print-only", b"--auto-pick", b"--provider"),
    "config": (b"Print configuration file path", b"Set a configuration value"),
    "agents": (b"agents show reviewer", b"--user"),
    "skills": (b"skills show commit-message", b"--user"),
    "version": (),
}


class HelpTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="term-llm-help-")
        self.addCleanup(temp.cleanup)
        self.cwd = Path(temp.name)
        home = self.cwd / "home"
        self.xdg = self.cwd / "xdg"
        home.mkdir()
        self.xdg.mkdir()
        # Whitelist the environment; do not read the caller's settings or use
        # the default Ollama port even if dispatch regresses.
        self.env = {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(self.xdg),
            "PATH": "/usr/bin:/bin",
            "BLOOD_BASE_URL": "http://127.0.0.1:1/v1",
        }

    def run_cli(self, *args, stdin=subprocess.DEVNULL):
        try:
            return subprocess.run(
                [str(BINARY), *args],
                cwd=self.cwd,
                env=self.env,
                stdin=stdin,
                capture_output=True,
                timeout=TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            self.fail(f"{args!r} did not exit within {TIMEOUT}s")

    def stdout(self, *args, stdin=subprocess.DEVNULL):
        proc = self.run_cli(*args, stdin=stdin)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, b"")
        self.assertTrue(proc.stdout.endswith(b"\n"), proc.stdout)
        return proc.stdout

    def assert_failed(self, proc):
        self.assertGreater(proc.returncode, 0, proc)
        self.assertEqual(proc.stdout, b"")
        self.assertTrue(proc.stderr.strip(), proc)

    def test_root_help_aliases(self):
        help_text = self.stdout("--help")
        self.assertEqual(self.stdout("-h"), help_text)
        self.assertEqual(self.stdout("help"), help_text)
        for token in (b"usage", b"term-llm", b"--version", b"ask", b"exec", b"config"):
            with self.subTest(token=token):
                self.assertIn(token, help_text.lower())

    def test_subcommand_help_aliases(self):
        root = self.stdout("--help")
        for topic, tokens in HELP_TOPICS.items():
            with self.subTest(topic=topic):
                help_text = self.stdout(topic, "--help")
                self.assertNotEqual(help_text, root)
                self.assertEqual(self.stdout(topic, "-h"), help_text)
                self.assertEqual(self.stdout("help", topic), help_text)
                self.assertIn(topic.encode(), help_text)
                for token in tokens:
                    self.assertIn(token, help_text)
        self.assertEqual(self.stdout("help", "config", "set"), self.stdout("config", "set", "--help"))
        self.assertEqual(self.stdout("help", "-h"), root)
        self.assertNotIn(b"--config", root)
        self.assertNotIn(b"\n  db ", root)

    def test_ask_help_documents_go_flag_types_and_supported_surface(self):
        help_text = self.stdout("ask", "--help")
        for token in (
            b"-p, --provider string", b"-m, --system-message string", b"-f, --file strings",
            b"-t, --text", b"--porcelain", b"without tool status lines", b"--json",
            b"Emit JSONL event stream on stdout", b"--timeout duration", b"--max-turns",
            b"--max-output-tokens", b"--tools string", b"--no-search", b"--no-web-fetch",
            b"main.go:11-22", b"--resume", b"--agent", b"--skills", b"Global Flags:",
        ):
            with self.subTest(token=token):
                self.assertIn(token, help_text)
        for unsupported in (b"--progressive ", b"--no-spinner", b"--trace"):
            with self.subTest(unsupported=unsupported):
                self.assertNotIn(unsupported, help_text)
        invalid = self.run_cli("ask", "--no-session", "--resume=#1", "question")
        self.assert_failed(invalid)
        self.assertIn(b"session storage is disabled; cannot resume", invalid.stderr)
        for args, diagnostic in [(("--agent",), b"flag needs an argument"),
                                 (("--skills=../invalid", "Question"), b"invalid skill selector")]:
            invalid = self.run_cli("ask", *args)
            self.assert_failed(invalid)
            self.assertIn(diagnostic, invalid.stderr)

    def test_exec_help_documents_interactive_controls_and_safety(self):
        help_text = self.stdout("exec", "--help")
        for token in (
            b"shows an interactive selection UI", b"execute the highest-likelihood suggestion",
            b"TERM_LLM_ALLOW_AUTORUN=1", b"--print-only or --auto-pick explicitly",
            b"Print command instead of executing",
        ):
            with self.subTest(token=token):
                self.assertIn(token, help_text)

    def test_version_aliases(self):
        version = self.stdout("--version")
        self.assertEqual(self.stdout("version"), version)
        self.assertEqual(version, b"term-llm version blood (commit: f3e656eb6, built: unknown)\n")

    def test_unknown_command_and_help_topic(self):
        unknown = "unsupported-help-test-command"
        for args in ((unknown,), ("help", unknown)):
            with self.subTest(args=args):
                proc = self.run_cli(*args)
                self.assert_failed(proc)
                self.assertIn(b"unknown", proc.stderr.lower())
                if args == (unknown,):
                    self.assertIn(unknown.encode(), proc.stderr)

    def test_help_and_version_ignore_broken_config(self):
        commands = (("--help",), ("ask", "--help"), ("help", "exec"), ("--version",), ("version",))
        expected = {args: self.stdout(*args) for args in commands}
        self.assertIn(b"default_provider:", self.stdout("config", "show"))
        bad_xdg = self.cwd / "broken-xdg"
        discovered = bad_xdg / "term-llm" / "config.yaml"
        discovered.parent.mkdir(parents=True)
        broken = self.cwd / "broken.yaml"
        for path in (discovered, broken):
            path.write_text("exec:\n  suggestions: not-an-integer\n", encoding="utf-8")
        missing = self.cwd / "missing.yaml"

        cases = (
            ("discovery", {"XDG_CONFIG_HOME": str(bad_xdg)}, ()),
            ("env override", {"TERM_LLM_CONFIG": str(broken)}, ()),
            ("explicit malformed", {}, ("--config", str(broken))),
            ("explicit missing", {}, (f"--config={missing}",)),
        )
        clean_env = self.env.copy()
        for label, extra_env, prefix in cases:
            with self.subTest(source=label):
                self.env = clean_env | extra_env
                # Positive control: this config really fails when a command loads it.
                self.assert_failed(self.run_cli(*prefix, "config", "show"))
                for args, text in expected.items():
                    with self.subTest(args=args):
                        self.assertEqual(self.stdout(*prefix, *args), text)

    def test_help_does_not_wait_for_stdin_eof(self):
        for args in (("--help",), ("ask", "--help"), ("exec", "--print-only", "--help")):
            with self.subTest(args=args):
                expected = self.stdout(*args)
                read_fd, write_fd = os.pipe()
                try:
                    # Keep the writer open and send nothing. Passing input=b""
                    # to subprocess.run would close stdin and not detect a read.
                    self.assertEqual(self.stdout(*args, stdin=read_fd), expected)
                finally:
                    os.close(read_fd)
                    os.close(write_fd)


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm [unittest args...]")
    BINARY = Path(sys.argv.pop(1)).resolve(strict=True)
    unittest.main()

#!/usr/bin/env python3
"""Hermetic chat CLI checks: python3 -B tests/chat/test_chat_cli.py ./term-llm [-v].

Covers help dispatch, non-TTY refusal, invalid flags before any network, and
that interactive chat uses only the driver's local temporary config.
"""

from __future__ import annotations

import errno
import fcntl
import os
from pathlib import Path
import pty
import re
import select
import socket
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unittest


BINARY: Path | None = None
TIMEOUT = 4
QUICK = 2.0


class CountingListener:
    """Loopback TCP listener that counts connection attempts."""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.05)
        self.port = self.sock.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}/v1"
        self.count = 0
        self._running = True
        self._thread = threading.Thread(target=self._accept, daemon=True)
        self._thread.start()

    def _accept(self):
        while self._running:
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self.count += 1
            conn.close()

    def close(self):
        self._running = False
        try:
            self.sock.close()
        finally:
            self._thread.join(timeout=1)


class ChatCliCase(unittest.TestCase):
    def setUp(self):
        self.listener = CountingListener()
        self.addCleanup(self.listener.close)
        temp = tempfile.TemporaryDirectory(prefix="chat-cli-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / "home"
        self.xdg = self.root / "xdg"
        self.home.mkdir()
        self.xdg.mkdir()

    def env(self, **extra):
        # Whitelist the environment: never inherit the caller's settings.
        env = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.xdg),
            "PATH": "/usr/bin:/bin",
            "TERM": "xterm-256color",
            "LC_ALL": "C.UTF-8",
            "SHELL": "/bin/sh",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "BLOOD_BASE_URL": self.listener.url,
        }
        env.update(extra)
        return {key: value for key, value in env.items() if value is not None}

    def run_cli(self, *args, env=None, timeout=TIMEOUT):
        return subprocess.run(
            [str(BINARY), *args],
            cwd=str(self.root),
            env=self.env() if env is None else env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )

    def stdout(self, *args, env=None):
        proc = self.run_cli(*args, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, b"")
        self.assertTrue(proc.stdout.endswith(b"\n"), proc.stdout)
        self.assertNotIn(b"\x1b", proc.stdout)
        return proc.stdout.decode("utf-8")

    def run_pty(self, *args, env=None, timeout=TIMEOUT):
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
        proc = subprocess.Popen(
            [str(BINARY), *args],
            cwd=str(self.root),
            env=self.env() if env is None else env,
            stdin=slave,
            stdout=slave,
            stderr=slave,
            start_new_session=True,
            close_fds=True,
        )
        os.close(slave)
        output = bytearray()
        deadline = time.monotonic() + timeout
        try:
            while True:
                if select.select([master], [], [], 0.02)[0]:
                    try:
                        chunk = os.read(master, 65536)
                    except OSError as exc:
                        if exc.errno != errno.EIO:
                            raise
                        chunk = b""
                    if chunk:
                        output.extend(chunk)
                    elif proc.poll() is not None:
                        break
                if proc.poll() is not None:
                    while select.select([master], [], [], 0)[0]:
                        try:
                            chunk = os.read(master, 65536)
                        except OSError:
                            break
                        if not chunk:
                            break
                        output.extend(chunk)
                    break
                if time.monotonic() >= deadline:
                    proc.kill()
                    proc.wait()
                    self.fail(f"{args!r} did not exit within {timeout}s: {bytes(output)!r}")
        finally:
            os.close(master)
        return proc.returncode, bytes(output)

    def assert_no_network(self):
        # Give a stray connection a moment to register before checking.
        time.sleep(0.02)
        self.assertEqual(self.listener.count, 0)


class HelpTopicTests(ChatCliCase):
    def test_chat_help_topic_without_loading_config(self):
        # A malformed discovered config must not affect help.
        poison = self.xdg / "term-llm"
        poison.mkdir()
        (poison / "config.yaml").write_text(
            "exec:\n  suggestions: not-an-integer\n", encoding="utf-8"
        )
        # Positive control: this config really fails when a command loads it.
        failed = self.run_cli("config", "show")
        self.assertNotEqual(failed.returncode, 0)
        self.assert_no_network()

        text = self.stdout("help", "chat")
        self.assertEqual(self.stdout("chat", "--help"), text)
        self.assertEqual(self.stdout("chat", "-h"), text)
        self.assert_no_network()

        self.assertIn("term-llm [--config PATH] chat [flags] [prompt]", text)
        self.assertIn("Requires terminals on stdin, stdout, and stderr.", text)
        for option in (
            "-p, --provider ollama[:MODEL]",
            "-m, --system-message",
            "--timeout",
            "--no-spinner",
            "--prompt",
            "--resume",
            "--agent",
            "--skills",
            "--max-turns",
            "-h, --help",
        ):
            self.assertIn(option, text)
        for control in (
            "Keyboard shortcuts:",
            "Shift+Enter",
            "PageUp/Down",
            "/clear",
            "/new",
            "/model",
            "/system",
            "/user",
            "/help",
            "/quit",
            "/file PATH",
            "/export PATH",
            "/copy",
            "--approval", "Shift+Tab", "Guardian",
            "--tools spawn_script",
            "/code JS",
            "/inspect",
            "/transcript", "--mcp", "Ctrl+T",
            "--yolo", "Ctrl+R", "Ctrl+S", "/compact", "/handover", "/reload",
        ):
            self.assertIn(control, text)
        # Pinned Go chat --help and showHelpModal document these shortcuts and
        # commands. The Blood-only supported CLI flag boundary still applies.
        for unsupported in (
            "--worktree",
            "--json",
            "--debug",
            "--auto-pick",
            "--shell",
            "--no-search",
        ):
            self.assertNotIn(unsupported, text)
        self.assertFalse(text.endswith("\n\n"), repr(text[-40:]))
        (poison / "config.yaml").write_text("{}\n", encoding="utf-8")
        for args, diagnostic in [(("--agent",), b"--agent requires a value"),
                                 (("--skills=../invalid",), b"invalid skill selector"),
                                 (("--max-turns=invalid",), b"expected signed integer")]:
            code, output = self.run_pty("chat", *args)
            self.assertEqual(code, 1, output)
            self.assertIn(diagnostic, output)
        invalid = self.run_cli("sessions", "list", "--resume=#1")
        self.assertNotEqual(invalid.returncode, 0)
        self.assertIn(b"unsupported sessions option", invalid.stderr)
        self.assert_no_network()

        root_help = self.stdout("--help")
        self.assertIn("chat", root_help)
        self.assert_no_network()

    def test_unknown_help_topic_fails(self):
        proc = self.run_cli("help", "nope")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn(b"unknown help topic", proc.stderr)
        self.assert_no_network()


class NonTtyTests(ChatCliCase):
    def assert_refusal(self, code, output, expected):
        self.assertNotEqual(code, 0, output)
        self.assertNotIn(b"\x1b[?1049h", output)
        self.assertNotIn(b"\x1b[?25l", output)
        visible = output.decode("utf-8", "replace").strip()
        self.assertTrue(visible, "refusal message is empty")
        self.assertRegex(visible.lower(), expected)
        self.assert_no_network()

    def test_refuses_non_tty_quickly(self):
        with self.subTest("pipes"):
            started = time.monotonic()
            proc = self.run_cli("chat")
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, QUICK)
            self.assert_refusal(
                proc.returncode, proc.stdout + proc.stderr, r"terminal|tty|interactive"
            )

        with self.subTest("term-dumb"):
            code, output = self.run_pty("chat", env=self.env(TERM="dumb"))
            self.assert_refusal(code, output, r"terminal|tty|dumb")

        with self.subTest("stdout-not-tty"):
            master, slave = pty.openpty()
            try:
                proc = subprocess.Popen(
                    [str(BINARY), "chat"],
                    cwd=str(self.root),
                    env=self.env(),
                    stdin=slave,
                    stdout=subprocess.PIPE,
                    stderr=slave,
                    start_new_session=True,
                    close_fds=True,
                )
                os.close(slave)
                slave = None
                try:
                    out, _ = proc.communicate(timeout=TIMEOUT)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.communicate()
                    self.fail("chat did not refuse piped stdout")
                message = bytearray()
                while select.select([master], [], [], 0)[0]:
                    try:
                        chunk = os.read(master, 65536)
                    except OSError:
                        break
                    if not chunk:
                        break
                    message.extend(chunk)
            finally:
                if slave is not None:
                    os.close(slave)
                os.close(master)
            self.assertNotIn(b"\x1b[?1049h", out)
            self.assert_refusal(proc.returncode, out + bytes(message), r"terminal|tty|interactive")


class InvalidFlagTests(ChatCliCase):
    def test_invalid_flags_fail_without_network(self):
        cases = (
            (("chat", "--bogus"), r"unknown chat option"),
            (("chat", "-Z"), r"unknown chat option"),
            (("chat", "--provider=zen!:tag"), r"invalid -p/--provider name"),
            (("chat", "--provider"), r"--provider.*value|value.*--provider"),
            (("chat", "--timeout=soon"), r"timeout|duration|deadline|invalid"),
            (("chat", "--no-spinner=maybe"), r"no-spinner"),
        )
        for args, expected in cases:
            with self.subTest(args=args):
                code, output = self.run_pty(*args)
                visible = output.decode("utf-8", "replace")
                self.assertNotEqual(code, 0, visible)
                self.assertNotIn("\x1b[?1049h", visible)
                self.assertRegex(visible.lower(), expected)
                self.assert_no_network()


class TempConfigTests(ChatCliCase):
    def test_chat_uses_only_local_temp_config(self):
        from chat_driver import Chat

        with Chat(
            args=(),
            turns=[["Ready"]],
            start=0.08,
            gap=0.06,
            cols=80,
            rows=24,
            env=None,
            config_suffix="",
        ) as s:
            root = Path(s.root).resolve()
            self.assertIn(Path(tempfile.gettempdir()).resolve(), root.parents)
            config = root / ".config" / "term-llm" / "config.yaml"
            self.assertTrue(config.is_file(), sorted(map(str, root.rglob("*"))))
            text = config.read_text(encoding="utf-8")
            model_match = re.search(r"^\s*model:\s*(\S+)\s*$", text, re.M)
            base_match = re.search(r"^\s*base_url:\s*(\S+)\s*$", text, re.M)
            self.assertIsNotNone(model_match, text)
            self.assertIsNotNone(base_match, text)
            model = model_match.group(1)
            base_url = base_match.group(1)
            self.assertEqual(model, "fixture")
            self.assertTrue(base_url.startswith("http://127.0.0.1:"), base_url)
            self.assertTrue(base_url.endswith("/v1"), base_url)

            # The child was launched with the temporary HOME/XDG only.
            environ = Path(f"/proc/{s.pid}/environ").read_bytes().split(b"\0")
            child_env = {}
            for item in environ:
                if b"=" in item:
                    key, value = item.split(b"=", 1)
                    child_env[key.decode()] = value.decode()
            self.assertEqual(Path(child_env["HOME"]).resolve(), root)
            self.assertEqual(Path(child_env["XDG_CONFIG_HOME"]).resolve(), root / ".config")
            self.assertNotIn("TERM_LLM_CONFIG", child_env)
            self.assertNotIn("BLOOD_BASE_URL", child_env)

            self.assertEqual(s.requests, [])
            s.send("confirm temp config\r")
            s.expect("Ready", timeout=5)
            self.assertEqual(len(s.requests), 1)
            request = s.requests[0]
            self.assertEqual(request.get("model"), model)
            messages = request.get("messages")
            self.assertIsInstance(messages, list)
            self.assertTrue(messages)
            self.assertEqual(messages[0].get("role"), "system")
            self.assertEqual(messages[-1].get("role"), "user")
            self.assertEqual(messages[-1].get("content"), "confirm temp config")
            self.assertEqual(s.quit(), 0)


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm [unittest args...]")
    BINARY = Path(sys.argv[1]).resolve(strict=True)
    # Keep sys.argv[1] intact: chat_driver resolves it as the executable.
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])

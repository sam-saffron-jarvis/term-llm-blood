#!/usr/bin/env python3
"""ChatGPT provider HTTP failures fail closed without token or body leaks:
python3 -B tests/providers/test_chatgpt_errors.py ./term-llm."""

import errno
import fcntl
import json
import os
import pty
import re
import select
import struct
import subprocess
import sys
import termios
import time
import unittest

from chatgpt_driver import GPT


STATUSES = (401, 403, 429, 500)
# Go authenticates a second time on 401 and 403. It resends 429 and 5xx too,
# unless the server asks for a wait beyond its 30 minute window, as here.
POSTS = {401: 2, 403: 2, 429: 1, 500: 1}
PROMPT = "Synthetic provider error probe"
REPLY = "HELLO-GPT"
BODY_CANARY = "BLOOD-GPT-ERROR-BODY-CANARY"

# Same visible-text unfolding as chat_driver: absolute row moves split rows.
_ESCAPE = re.compile(
    r'(?P<row>(?:\x1b\[|\x9b)[0-9;]*[Hf])'
    r'|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]'
    r'|(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c|$)'
    r'|[\x00-\x08\x0b-\x1f\x7f-\x9f]'
)


def visible(raw):
    text = _ESCAPE.sub(lambda m: "\n" if m.group("row") else "",
                       bytes(raw).decode("utf-8", "replace"))
    return re.sub(r"\s+", " ", text)


def configure_error(g, status):
    """Send a synthetic provider error body that would leak if echoed raw."""
    payload = (BODY_CANARY + " " + g.token).encode("ascii")
    g.status = status
    g.turns = [REPLY] * POSTS[status]
    g.error_headers = {"Retry-After": "3600"} if status in (429, 500) else {}
    g.raw = json.dumps({"error": {"message": payload.decode("ascii"),
                                  "code": "server_error"}}).encode("ascii")


class GptErrors(unittest.TestCase):
    def assert_redacted(self, output, label):
        self.assertNotIn(BODY_CANARY, output, label + " leaked provider body")
        self.assertNotIn("HELLO-GPT", output, label + " printed a scripted reply")

    def test_ask_http_errors_fail_closed(self):
        for status in STATUSES:
            with self.subTest(status=status), GPT() as g:
                configure_error(g, status)
                result = g.run("ask", PROMPT, timeout=12)

                self.assertEqual(len(g.requests), POSTS[status],
                                 f"wrong ask attempts for HTTP {status}")
                self.assertGreater(result.returncode, 0,
                                   f"ask did not fail closed on HTTP {status}")
                self.assertFalse(result.stdout,
                                 f"ask wrote stdout on HTTP {status}")
                error = result.stderr.decode("utf-8", "replace")
                self.assertTrue(error.strip(),
                                f"ask missing diagnostic on HTTP {status}")
                self.assertIn(f"HTTP {status}", error,
                              f"ask missing HTTP status on HTTP {status}")
                self.assertIn("ChatGPT", error,
                              f"ask missing provider context on HTTP {status}")
                self.assertFalse(g.token in error or
                                 g.token.encode("ascii") in result.stderr or
                                 g.token.encode("ascii") in result.stdout,
                                 f"ask leaked proxy token on HTTP {status}")
                self.assert_redacted(error, "ask")
                self.assertNotIn(REPLY, error, f"ask printed reply on HTTP {status}")

    def run_chat(self, g, status):
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 120, 0, 0))
        env = {str(key): str(value) for key, value in g.env.items()
               if value is not None}
        env.setdefault("SHELL", "/bin/sh")
        env.setdefault("TERM_LLM_SKIP_UPDATE_CHECK", "1")
        proc = subprocess.Popen(
            [str(g.binary), "chat", "--prompt", PROMPT],
            cwd=str(g.root), env=env,
            stdin=slave, stdout=slave, stderr=slave,
            start_new_session=True, close_fds=True,
        )
        os.close(slave)
        raw = bytearray()

        def pump(seconds):
            end = time.monotonic() + seconds
            while True:
                left = end - time.monotonic()
                if left <= 0:
                    return
                if select.select([master], [], [], min(left, .05))[0]:
                    try:
                        chunk = os.read(master, 65536)
                    except OSError as exc:
                        if exc.errno == errno.EIO:
                            return
                        raise
                    if not chunk:
                        return
                    raw.extend(chunk)
                elif proc.poll() is not None:
                    return

        try:
            expected = f"HTTP {status}"
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                pump(.05)
                if expected in visible(raw) or proc.poll() is not None:
                    break
            text = visible(raw)
            self.assertIn(expected, text,
                          f"chat missing HTTP status on HTTP {status}")
            self.assertIn("ChatGPT", text,
                          f"chat missing provider context on HTTP {status}")

            # Give any implicit retry time to happen before checking the wire.
            pump(.6)
            self.assertEqual(len(g.requests), POSTS[status],
                             f"wrong chat attempts for HTTP {status}")
            self.assertTrue(g.token.encode("ascii") not in raw and
                            g.token not in visible(raw),
                            f"chat leaked proxy token on HTTP {status}")
            self.assert_redacted(visible(raw), "chat")
            self.assert_redacted(raw.decode("utf-8", "replace"), "chat raw")

            self.assertIsNone(proc.poll(),
                              f"chat exited on HTTP {status} before /quit")
            os.write(master, b"/quit\r")
            # Keep draining: a small PTY buffer would block the exiting chat.
            deadline = time.monotonic() + 5
            while proc.poll() is None and time.monotonic() < deadline:
                pump(.05)
            code = proc.poll()
            self.assertIsNotNone(code, f"chat did not quit after HTTP {status}")
            pump(.1)
            self.assertEqual(code, 0, f"chat /quit exit on HTTP {status}")
            self.assertTrue(g.token.encode("ascii") not in raw,
                            f"chat leaked proxy token at exit on HTTP {status}")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            os.close(master)

    def test_chat_http_errors_fail_closed(self):
        for status in STATUSES:
            with self.subTest(status=status), GPT() as g:
                configure_error(g, status)
                self.run_chat(g, status)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(f"usage: {sys.argv[0]} ./term-llm [unittest options]")
    # Leave argv[1] in place for the fixture until unittest has finished.
    unittest.main(argv=[sys.argv[0], *sys.argv[2:]])

#!/usr/bin/env python3
"""Drive the real exec approval UI: python3 -B tests/exec/test_tty.py ./term-llm."""

from contextlib import contextmanager
import errno
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import pty
from queue import Queue
import re
import select
import signal
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unittest


TIMEOUT = 10
FIRST = "printf '%s' ranked-first > first.txt"
SECOND = "printf '%s' explicitly-chosen > second.txt"


@contextmanager
def provider():
    requests = Queue()
    response = json.dumps({
        "id": "tty-test",
        "object": "chat.completion",
        "choices": [{
            "index": 0,
            "finish_reason": "tool_calls",
            "message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": "tty-suggestions",
                    "type": "function",
                    "function": {
                        "name": "suggest_commands",
                        "arguments": json.dumps({"suggestions": [
                            {"command": SECOND, "explanation": "Second", "likelihood": 6},
                            {"command": FIRST, "explanation": "First", "likelihood": 10},
                        ]}),
                    },
                }],
            },
        }],
    }).encode()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.connection.settimeout(TIMEOUT)
            self.rfile.read(int(self.headers["Content-Length"]))
            requests.put(self.path)
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", requests
        finally:
            server.shutdown()
            thread.join(TIMEOUT)


class Terminal:
    def __init__(self, master):
        self.master = master
        self.output = bytearray()
        self.deadline = time.monotonic() + TIMEOUT

    def remaining(self):
        return max(0, self.deadline - time.monotonic())

    def read(self):
        remaining = self.remaining()
        if not remaining or not select.select([self.master], [], [], remaining)[0]:
            raise AssertionError(f"PTY timed out; stderr: {bytes(self.output)!r}")
        try:
            chunk = os.read(self.master, 4096)
        except OSError as exc:
            if exc.errno != errno.EIO:  # Linux signals closure of the slave with EIO.
                raise
            chunk = b""
        self.output.extend(chunk)
        return bool(chunk)

    def expect(self, pattern, start=0):
        while not (match := re.search(pattern, self.output[start:], re.MULTILINE)):
            if not self.read():
                raise AssertionError(f"missing {pattern!r}; stderr: {bytes(self.output)!r}")
        return start + match.end()

    def send(self, data):
        os.write(self.master, data)


@contextmanager
def interactive(cwd, url):
    home, config = cwd / "home", cwd / "xdg"
    home.mkdir()
    config.mkdir()
    env = {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(config),
        "TMPDIR": str(cwd),
        "PATH": "/usr/bin:/bin",
        "TERM": "dumb",
        "LC_ALL": "C",
        "BLOOD_BASE_URL": url,
        "BLOOD_MODEL": "tty-fixture",
    }
    master, slave = pty.openpty()
    try:
        with tempfile.TemporaryFile(dir=cwd) as stdout:
            settings = termios.tcgetattr(slave)
            settings[3] = (settings[3] | termios.ICANON) & ~termios.ECHO
            settings[6][termios.VEOF] = b"\x04"
            termios.tcsetattr(slave, termios.TCSANOW, settings)
            child = subprocess.Popen(
                [BINARY, "exec", "synthetic approval test"], cwd=cwd, env=env,
                stdin=slave, stderr=slave, stdout=stdout, start_new_session=True,
            )
            try:
                os.close(slave)
                slave = None
                yield Terminal(master), child, stdout
            finally:
                if child.poll() is None:
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    child.wait(timeout=TIMEOUT)
    finally:
        if slave is not None:
            os.close(slave)
        os.close(master)


class InteractiveExec(unittest.TestCase):
    def exercise(self, selection, confirmation=None, executed=False):
        with tempfile.TemporaryDirectory(prefix="term-llm-tty-") as tmp, provider() as (url, requests):
            cwd = Path(tmp)
            first, second = cwd / "first.txt", cwd / "second.txt"
            with interactive(cwd, url) as (tty, child, stdout):
                # The wire order is deliberately reversed. Match the actual command
                # in each numbered entry and wait for both before sending any input.
                after_first = tty.expect(rb"^[ \t]*(?:1[.):]|\[1\])[ \t]+[^\r\n]*" + re.escape(FIRST.encode()))
                tty.expect(rb"^[ \t]*(?:2[.):]|\[2\])[ \t]+[^\r\n]*" + re.escape(SECOND.encode()), after_first)
                self.assertFalse(first.exists() or second.exists(), "ran before selection")
                before_selection = len(tty.output)
                tty.send(selection)
                if confirmation is not None:
                    tty.expect(re.escape(SECOND.encode()), before_selection)
                    self.assertFalse(first.exists() or second.exists(), "ran before confirmation")
                    tty.send(confirmation)
                while tty.read():
                    pass
                self.assertEqual(child.wait(timeout=tty.remaining()), 0, bytes(tty.output))
                stdout.seek(0)
                self.assertEqual(stdout.read(), b"", "approval UI must stay on stderr")
            self.assertEqual(requests.qsize(), 1)
            self.assertEqual(requests.get_nowait(), "/v1/chat/completions")
            self.assertFalse(first.exists(), "unselected top-ranked command ran")
            if executed:
                self.assertEqual(second.read_bytes(), b"explicitly-chosen")
            else:
                self.assertFalse(second.exists(), "command ran without explicit approval")

    def test_select_second_and_confirm(self):
        self.exercise(b"2\n", b"y\n", executed=True)

    def test_decline(self):
        self.exercise(b"2\n", b"n\n")

    def test_explicit_cancel_at_selection(self):
        self.exercise(b"q\n")

    def test_empty_selection_cancels(self):
        self.exercise(b"\n")

    def test_cancel_at_confirmation(self):
        self.exercise(b"2\n", b"\n")

    def test_eof_at_selection(self):
        # In canonical mode an empty-line VEOF makes read return zero without
        # closing the PTY (which would conflate EOF with terminal hangup).
        self.exercise(b"\x04")

    def test_eof_at_confirmation(self):
        self.exercise(b"2\n", b"\x04")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(f"usage: {sys.argv[0]} ./term-llm [unittest args]")
    BINARY = Path(sys.argv.pop(1)).resolve(strict=True)
    unittest.main()

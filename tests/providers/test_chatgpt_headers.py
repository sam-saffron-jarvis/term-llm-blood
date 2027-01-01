#!/usr/bin/env python3
"""Check ChatGPT proxy discovery, one authorized POST, and no auth leaks.

Run with python3 -B tests/providers/test_chatgpt_headers.py ./term-llm.

The GPT driver supplies a synthetic loopback proxy that validates the Bearer
credential on discovery GET and Responses POST. Chat runs in a private PTY.
"""

import errno
import fcntl
import json
import os
import pty
import re
import select
import signal
import struct
import termios
import time

from chatgpt_driver import GPT


ANSWER = "HELLO-GPT"
PROMPT = "Say hello."

_ESCAPE = re.compile(
    r"(?:\x1b\[|\x9b)[0-9;?]*[ -/]*[@-~]"
    r"|(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c|$)"
    r"|(?:\x1b[P^_X]|[\x90\x98\x9e\x9f])[^\x1b\x9c]*(?:\x1b\\|\x9c|$)"
    r"|\x1b[ -/]*[0-~]?"
)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def visible(data):
    """Terminal bytes without escape sequences or control characters."""
    return _CONTROL.sub("", _ESCAPE.sub("", data.decode("utf-8", "replace")))


def run_chat(g, prompt=PROMPT, timeout=8):
    """Run one interactive chat turn in a private PTY and quit cleanly."""
    env = dict(g.env)
    env.setdefault("TERM", "xterm-256color")
    argv = [g.binary, "chat"]
    pid, fd = pty.fork()
    if pid == 0:
        try:
            os.chdir(g.root)
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
            os.execve(g.binary, argv, env)
        finally:
            os._exit(127)

    raw = bytearray()
    state = {"eof": False, "reaped": False}

    def drain(seconds):
        deadline = time.monotonic() + seconds
        while not state["eof"]:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if not select.select([fd], [], [], remaining)[0]:
                break
            try:
                chunk = os.read(fd, 65536)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                chunk = b""
            if not chunk:
                state["eof"] = True
                break
            raw.extend(chunk)

    def wait_until(check, label, limit):
        deadline = time.monotonic() + limit
        while not check():
            remaining = deadline - time.monotonic()
            if state["eof"] or remaining <= 0:
                raise AssertionError((label, visible(bytes(raw))[-800:]))
            drain(min(0.05, remaining))

    try:
        # Wait for the initial chat paint before typing into the terminal.
        wait_until(lambda: visible(bytes(raw)).strip() != "", "no chat paint", 5)
        start = len(raw)
        os.write(fd, (prompt + "\r").encode())
        wait_until(lambda: ANSWER in visible(bytes(raw[start:])), "missing answer", timeout)
        os.write(fd, b"/quit\r")

        deadline = time.monotonic() + 5
        status = None
        while time.monotonic() < deadline:
            drain(0.05)
            pid_done, status = os.waitpid(pid, os.WNOHANG)
            if pid_done:
                state["reaped"] = True
                break
        if not state["reaped"]:
            raise AssertionError(("chat did not quit", visible(bytes(raw))[-800:]))
        code = os.waitstatus_to_exitcode(status)
        assert code == 0, ("chat exit status", code, visible(bytes(raw))[-800:])
        drain(0.05)
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
        if not state["reaped"]:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass
    return bytes(raw)


def assert_no_auth_in_output_or_body(g, raw):
    token = g.token.encode("utf-8")
    bodies = json.dumps(g.requests, ensure_ascii=False).encode("utf-8")
    assert token not in raw, "proxy token leaked into chat output"
    assert token not in bodies, "proxy token leaked into POST body"
    # Credential headers belong on the wire only, never in the decoded body
    # or anything painted to the terminal.
    for label, text in (("output", visible(raw).lower()),
                        ("body", bodies.decode("utf-8").lower())):
        assert "authorization" not in text, ("authorization in " + label, text[-400:])
        assert "bearer" not in text, ("bearer in " + label, text[-400:])


with GPT() as g:
    raw = run_chat(g)
    assert g.gets >= 1, ("no discovery GET observed", g.gets)
    assert len(g.requests) == 1, ("expected one POST", g.requests)
    assert ANSWER in visible(raw), raw[-800:]
    assert_no_auth_in_output_or_body(g, raw)

print("OK: GPT chat discovered the proxy route, sent one authorized POST, and leaked no auth")

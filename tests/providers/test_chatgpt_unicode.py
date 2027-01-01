#!/usr/bin/env python3
"""ChatGPT proxy chat: Unicode prompt and escaped JSON multiline response.

Run: python3 -B tests/providers/test_chatgpt_unicode.py ./term-llm
"""

from __future__ import annotations

import errno
import fcntl
import os
import pty
import re
import select
import signal
import struct
import termios
import time

from chatgpt_driver import GPT

# Strip terminal controls, treating absolute row positioning as a row boundary
# because chat paints rows with CUP rather than writing LF to the terminal.
_ESCAPE = re.compile(
    r'(?P<row>(?:\x1b\[|\x9b)[0-9;]*[Hf])'
    r'|(?:\x1b\[|\x9b)[0-?]*[ -/]*(?:[@-~]|$)'
    r'|(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c|$)'
    r'|(?:\x1b[P^_X]|[\x90\x98\x9e\x9f])[^\x1b\x9c]*(?:\x1b\\|\x9c|$)'
    r'|\x1b[ -/]*(?:[0-~]|$)'
    r'|[\x00-\x08\x0b-\x1f\x7f-\x9f]'
)

PROMPT = "Pr\u00e9f\u00e9r \U0001F680 caf\u00e9 \u4e16\u754c"
LINE1 = "Ligne 1: caf\u00e9 \U0001F680"
LINE2 = "Ligne 2: na\u00efve \u4e16\u754c"
LINE3 = "Ligne 3: fin"


def _visible(raw: bytes) -> str:
    return _ESCAPE.sub(
        lambda match: "\n" if match.group("row") else "",
        raw.decode("utf-8", errors="replace"),
    )


def _texts(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _texts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _texts(item)


def _child_env(g):
    env = getattr(g, "env", None)
    if callable(env):
        env = env()
    if isinstance(env, dict):
        return {str(k): str(v) for k, v in env.items() if v is not None}
    env = {
        "PATH": "/usr/bin:/bin",
        "TERM": "xterm-256color",
        "COLORTERM": "truecolor",
        "LC_ALL": "C.UTF-8",
        "SHELL": "/bin/sh",
        "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        "HOME": str(g.root),
    }
    config = getattr(g, "config", None)
    if config is not None:
        env["XDG_CONFIG_HOME"] = str(config)
    return env


class ChatProc:
    def __init__(self, g, cols=120, rows=40):
        self.raw = b""
        self.eof = False
        self.code = None
        self.offset = 0
        binary = str(g.binary)
        env = _child_env(g)
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            try:
                os.chdir(str(g.root))
                fcntl.ioctl(0, termios.TIOCSWINSZ,
                            struct.pack("HHHH", rows, cols, 0, 0))
                os.execve(binary, [binary, "chat"], env)
            finally:
                os._exit(127)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ,
                    struct.pack("HHHH", rows, cols, 0, 0))

    def read(self, dt):
        deadline = time.monotonic() + dt
        while not self.eof:
            remaining = deadline - time.monotonic()
            if not select.select([self.fd], [], [], max(0, remaining))[0]:
                break
            try:
                data = os.read(self.fd, 65536)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                data = b""
            if not data:
                self.eof = True
                break
            self.raw += data
            if time.monotonic() >= deadline:
                break

    @property
    def text(self):
        self.read(0)
        return _visible(self.raw)

    def send(self, data):
        pending = memoryview(data.encode() if isinstance(data, str) else data)
        while pending:
            pending = pending[os.write(self.fd, pending):]

    def expect(self, needle, timeout=6):
        deadline = time.monotonic() + timeout
        while True:
            history = self.text
            index = history.find(needle, self.offset)
            if index >= 0:
                self.offset = index + len(needle)
                return
            remaining = deadline - time.monotonic()
            if self.eof or remaining <= 0:
                raise AssertionError((needle, history[-1200:]))
            self.read(min(0.025, remaining))

    def finish(self, timeout=6):
        deadline = time.monotonic() + timeout
        while self.code is None:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.code = os.waitstatus_to_exitcode(status)
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError(("chat still running", self.text[-1200:]))
            if self.eof:
                time.sleep(min(0.01, remaining))
            else:
                self.read(min(0.025, remaining))
        self.read(0.05)
        return self.code

    def close(self):
        if self.code is None and self.pid:
            try:
                os.killpg(self.pid, signal.SIGKILL)
            except ProcessLookupError:
                try:
                    os.kill(self.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            try:
                os.waitpid(self.pid, 0)
            except ChildProcessError:
                pass
            self.code = -9
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


def main():
    with GPT() as g:
        # One Responses turn whose delta contains multiline Unicode. The driver
        # serializes these events as JSON, so the wire carries escaped newlines
        # and \uXXXX (including surrogate pairs for the emoji).
        g.turns = [[
            {"type": "response.output_text.delta",
             "delta": LINE1 + "\n" + LINE2},
            {"type": "response.output_text.delta", "delta": "\n" + LINE3},
            {"type": "response.completed",
             "response": {"id": "resp_unicode", "status": "completed",
                          "usage": {"input_tokens": 7, "output_tokens": 11,
                                    "total_tokens": 18}}},
        ]]

        proc = ChatProc(g)
        try:
            deadline = time.monotonic() + 6
            while not proc.text.strip():
                if proc.eof or time.monotonic() >= deadline:
                    raise AssertionError(("no initial chat paint",
                                          proc.text[-1200:]))
                proc.read(0.025)

            proc.send(PROMPT + "\r")
            proc.expect(LINE1)
            proc.expect(LINE2)
            proc.expect(LINE3)

            visible = proc.text
            for bad in ("\\u00e9", "\\u4e16", "\\ud83d", "caf\\u00e9",
                        "\\n" + LINE3):
                assert bad not in visible, (bad, visible[-1200:])

            assert len(g.requests) == 1, g.requests
            body = g.requests[0]
            assert body.get("model") == "gpt-6.2-sol", body.get("model")
            assert body.get("reasoning") == {"effort": "medium", "summary": "auto"}, (
                body.get("reasoning"))
            assert body.get("stream") is True, body.get("stream")
            assert body.get("store") is False, body.get("store")
            texts = list(_texts(body))
            assert any(PROMPT in text for text in texts), (PROMPT, texts)
            assert not any("Pr\\u00e9f" in text for text in texts), texts

            proc.send("/quit\r")
            code = proc.finish(timeout=6)
            assert code == 0, (code, proc.text[-1200:])
        finally:
            proc.close()

    print("OK: unicode chat prompt and escaped JSON multiline response render")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Candidate-only PTY regression for draining a rejected bracketed paste."""

import errno
import fcntl
import http.server
import json
import os
from pathlib import Path
import pty
import re
import select
import signal
import struct
import sys
import tempfile
import termios
import threading
import time


RAW_LIMIT = 128 * 1024
OPEN = b"\x1b[200~"
CLOSE = b"\x1b[201~"
WARNING = b"Paste exceeds 128 KiB; draft unchanged"
DRAFT = b"DRAFT_TO_KEEP "
VALID = b"NEW_PASTE_ONLY"
REPLY = "Quarantine fixture reply"
CSI = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]")
FOOTER = re.compile(rb"\x1b\[24;1H\x1b\[2K(.*?)\x1b\[\d+;\d+H\x1b\[\?25h", re.S)


def sse_packet(delta, finish_reason=None):
    choice = dict(index=0, delta=delta, finish_reason=finish_reason)
    return b"data: " + json.dumps({"choices": [choice]}).encode() + b"\n\n"


class Fixture(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 3

    def log_message(self, *_):
        pass

    def do_POST(self):
        self.close_connection = True
        self.server.posts.append(self.path)
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        try:
            length = int(self.headers["Content-Length"])
            if not 0 < length <= 1024 * 1024:
                raise ValueError("unexpected body size")
            self.server.requests.append(json.loads(self.rfile.read(length)))
        except (TypeError, ValueError, TimeoutError):
            self.send_error(400)
            return
        packets = (
            sse_packet({"content": REPLY}),
            sse_packet({}, "stop") + b"data: [DONE]\n\n",
        )
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Connection", "close")
            self.end_headers()
            for packet in packets:
                self.wfile.write(f"{len(packet):x}\r\n".encode() + packet + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
        except (BrokenPipeError, ConnectionResetError):
            pass


class Terminal:
    def __init__(self, fd):
        self.fd = fd
        self.raw = bytearray()
        self.eof = False

    def visible(self, offset=0):
        return CSI.sub(b"", self.raw[offset:])

    def step(self, timeout, pending=None):
        if self.eof:
            return 0
        reading, writing, _ = select.select(
            [self.fd], [self.fd] if pending else [], [], timeout
        )
        if reading:
            try:
                data = os.read(self.fd, 65536)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                data = b""
            self.eof = not data
            self.raw.extend(data)
            assert len(self.raw) <= 1024 * 1024, "excessive PTY output"
        if writing and not self.eof:
            try:
                return os.write(self.fd, pending[:4096])
            except BlockingIOError:
                pass
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                self.eof = True
        return 0

    def send(self, data):
        deadline = time.monotonic() + 10
        remaining = memoryview(data)
        while remaining:
            timeout = deadline - time.monotonic()
            assert not self.eof and timeout > 0, "could not deliver PTY input"
            remaining = remaining[self.step(min(timeout, .05), remaining):]

    def expect(self, predicate, description):
        deadline = time.monotonic() + 5
        while not predicate():
            timeout = deadline - time.monotonic()
            assert not self.eof and timeout > 0, (description, self.visible()[-400:])
            self.step(min(timeout, .05))

    def quiet(self, posts, duration):
        deadline = time.monotonic() + duration
        while True:
            assert not self.eof, "chat exited before explicit Enter"
            assert not posts, ("request before explicit Enter", len(posts))
            timeout = deadline - time.monotonic()
            if timeout <= 0:
                return
            self.step(min(timeout, .05))


def journey(terminal, server):
    terminal.expect(
        lambda: (b"\x1b[?1049h" in terminal.raw and b"\x1b[?2004h" in terminal.raw
                 and b"No messages yet" in terminal.visible()),
        "initial chat paint and bracketed paste mode",
    )
    terminal.send(DRAFT)
    terminal.expect(lambda: DRAFT.rstrip() in terminal.visible(), "draft paint")
    rejected_at = len(terminal.raw)

    terminal.send(OPEN + b"x" * RAW_LIMIT + b"!")  # exactly one byte over
    # CR would submit; Ctrl+U edits the draft and Ctrl+C twice would exit.
    # A nearly matching but false closer must not release quarantine either.
    terminal.send(b"\r\x1b[201X\x15\x03\x03DISCARDED_HEAD")
    terminal.quiet(server.posts, 1.25)
    terminal.send(b"\x1b[D\x05\x04DISCARDED_TAIL\r" + CLOSE[:4])
    terminal.quiet(server.posts, .2)
    assert WARNING not in terminal.visible(rejected_at), "warned before exact closer"

    terminal.send(CLOSE[4:])
    terminal.expect(lambda: WARNING in terminal.visible(rejected_at), "raw-limit warning")
    terminal.quiet(server.posts, .2)
    discarded_paint = terminal.visible(rejected_at)
    for unexpected in (b"DISCARDED_HEAD", b"DISCARDED_TAIL", b"Press Ctrl+C again", b"Details on"):
        assert unexpected not in discarded_paint, ("discarded input affected chat", unexpected)

    valid_at = len(terminal.raw)
    terminal.send(OPEN + VALID + CLOSE)
    terminal.expect(lambda: DRAFT + VALID in terminal.visible(valid_at), "recovered draft paint")
    terminal.quiet(server.posts, .25)
    submitted_at = len(terminal.raw)
    terminal.send(b"\r")
    terminal.expect(lambda: REPLY.encode() in terminal.visible(submitted_at), "fixture reply")
    assert server.posts == ["/v1/chat/completions"], ("POST count", len(server.posts))
    assert len(server.requests) == 1, ("parsed request count", len(server.requests))
    users = [m["content"] for m in server.requests[0]["messages"] if m["role"] == "user"]
    assert users == [(DRAFT + VALID).decode()], ("damaged user draft", list(map(len, users)))

    def idle_footer():
        for match in FOOTER.finditer(terminal.raw, submitted_at):
            footer = CSI.sub(b"", match[1])
            if b"fixture" in footer and not re.search(rb"\b(?:Thinking|Responding)\b", footer):
                return True
        return False

    terminal.expect(idle_footer, "idle footer after reply")
    terminal.send(b"/quit\r")


def run(binary, root, server):
    dirs = {key: root / name for key, name in (
        ("HOME", "home"), ("XDG_CONFIG_HOME", "config"), ("XDG_DATA_HOME", "data"),
        ("XDG_CACHE_HOME", "cache"), ("XDG_STATE_HOME", "state"),
        ("XDG_RUNTIME_DIR", "run"), ("TMPDIR", "tmp"),
    )}
    work = root / "work"
    for directory in (*dirs.values(), work):
        directory.mkdir()
    config = dirs["XDG_CONFIG_HOME"] / "term-llm"
    config.mkdir()
    (config / "config.yaml").write_text(
        "default_provider: ollama\nproviders:\n  ollama:\n    type: openai_compatible\n"
        f"    model: fixture\n    base_url: http://127.0.0.1:{server.server_port}/v1\n",
        encoding="utf-8",
    )
    env = {key: str(value) for key, value in dirs.items()}
    env.update(PATH="/usr/bin:/bin", TERM="xterm-256color", COLORTERM="truecolor",
               LC_ALL="C.UTF-8", SHELL="/bin/sh", TERM_LLM_SKIP_UPDATE_CHECK="1")
    argv = [str(binary), "chat", "--no-session", "--provider", "ollama:fixture",
            "--tools", "none", "--approval", "prompt"]
    pid, fd = pty.fork()
    if pid == 0:
        try:
            server.server_close()
            os.chdir(work)
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
            os.execve(binary, argv, env)
        finally:
            os._exit(127)

    reaped = False
    worker = threading.Thread(target=server.serve_forever, args=(.05,), daemon=True)
    try:
        os.set_blocking(fd, False)
        terminal = Terminal(fd)
        worker.start()
        journey(terminal, server)
        deadline = time.monotonic() + 5
        while True:
            finished, status = os.waitpid(pid, os.WNOHANG)
            if finished:
                reaped = True
                assert os.waitstatus_to_exitcode(status) == 0, ("nonzero chat exit", status)
                break
            assert time.monotonic() < deadline, "chat did not exit after /quit"
            if terminal.eof:
                time.sleep(.01)
            else:
                terminal.step(.05)
        assert len(server.posts) == 1, ("unexpected final request count", len(server.posts))
    finally:
        try:
            if not reaped:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                os.waitpid(pid, 0)
        finally:
            os.close(fd)
            if worker.ident is not None:
                server.shutdown()
                worker.join()


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit("usage: python3 -B tests/chat/test_paste_limits_quarantine.py /absolute/candidate")
    binary = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="a37-quarantine-") as root:
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
            server.posts = []
            server.requests = []
            run(binary, Path(root), server)
    print("OK: oversized paste stays quarantined through close; the draft remains intact")


if __name__ == "__main__":
    main()

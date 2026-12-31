"""Candidate-only PTY regression: an over-budget paste keeps the draft and caret."""

import errno
import fcntl
import http.server
import json
import os
from pathlib import Path
import pty
import queue
import re
import select
import signal
import struct
import sys
import tempfile
import termios
import threading
import time


CAP = 128 * 1024
WARNING = b"Paste exceeds draft limit; draft unchanged"
REPLY = b"DRAFT-LIMIT-ACK"
CSI = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]")
WAIT = 12


def paste(data):
    return b"\x1b[200~" + data + b"\x1b[201~"


def handler_for(captured):
    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 3

        def log_message(self, *_):
            pass

        def do_POST(self):
            self.close_connection = True
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            try:
                size = int(self.headers["Content-Length"])
                if not 0 < size <= 512 * 1024:
                    raise ValueError("unexpected request size")
                request = json.loads(self.rfile.read(size))
                user = [m["content"] for m in request["messages"] if m["role"] == "user"]
            except (ValueError, KeyError, TypeError, OSError):
                captured.put(None)
                self.send_error(400)
                return
            captured.put(user)
            chunks = [
                dict(index=0, delta={"content": REPLY.decode()}, finish_reason=None),
                dict(index=0, delta={}, finish_reason="stop"),
            ]
            body = b"".join(
                b"data: " + json.dumps({"choices": [chunk]}).encode() + b"\n\n"
                for chunk in chunks
            ) + b"data: [DONE]\n\n"
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    return Handler


class Terminal:
    def __init__(self, fd, pid):
        self.fd, self.pid = fd, pid
        self.raw = bytearray()
        self.eof = False
        self.status = None
        os.set_blocking(fd, False)

    def pump(self, timeout, writing=False):
        readable, writable, _ = select.select(
            [] if self.eof else [self.fd], [self.fd] if writing else [], [], timeout
        )
        if readable:
            try:
                data = os.read(self.fd, 65536)
            except BlockingIOError:
                return bool(writable)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                data = b""
            self.eof = not data
            self.raw.extend(data)
            assert len(self.raw) <= 512 * 1024, "excessive PTY output"
        return bool(writable)

    def send(self, data):
        deadline = time.monotonic() + WAIT
        pending = memoryview(data)
        while pending:
            remaining = deadline - time.monotonic()
            assert remaining > 0 and not self.eof, "PTY input did not drain"
            if self.pump(remaining, writing=True) and not self.eof:
                try:
                    pending = pending[os.write(self.fd, pending[:4096]):]
                except BlockingIOError:
                    continue

    def see(self, marker, since=0, *, raw=False):
        deadline = time.monotonic() + WAIT
        while True:
            output = self.raw[since:]
            if marker in (output if raw else CSI.sub(b"", output)):
                return
            remaining = deadline - time.monotonic()
            assert remaining > 0 and not self.eof, f"missing terminal marker {marker!r}"
            self.pump(remaining)

    def quit(self):
        self.send(b"/quit\r")
        deadline = time.monotonic() + WAIT
        while True:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.status = status
                assert os.waitstatus_to_exitcode(status) == 0, "chat exited unsuccessfully"
                return
            remaining = deadline - time.monotonic()
            assert remaining > 0, "chat did not exit after /quit"
            self.pump(min(.2, remaining))
            # The first Enter can reach the busy reader while SSE is finishing.
            # Retry Enter only: the already-typed /quit is never a provider turn.
            if not self.eof:
                try:
                    os.write(self.fd, b"\r")
                except BlockingIOError:
                    pass
                except OSError as exc:
                    if exc.errno != errno.EIO:
                        raise

    def close(self):
        os.close(self.fd)
        if self.status is None:
            try:
                os.kill(self.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.waitpid(self.pid, 0)


def exercise(terminal, captured):
    terminal.see(b"\x1b[?2004h", raw=True)
    terminal.see(b"Type a message")
    tail = b"DRAFT_TAIL!"
    room = CAP - 8 - len(tail) - 1
    line = b"0123456789abcdef synthetic draft row\n"
    rows, remainder = divmod(room, len(line))
    draft = line * rows + line[:remainder] + b"\n" + tail
    rejected = "界界界".encode()
    typed = b"~OK~"
    assert len(draft) == CAP - 8
    assert len(rejected) <= CAP < len(draft) + len(rejected)
    expected = draft[:-1] + typed + draft[-1:]
    assert len(expected) <= CAP

    start = len(terminal.raw)
    terminal.send(paste(draft))
    terminal.see(tail, start)
    assert captured.empty(), "initial multiline paste submitted before Enter"

    start = len(terminal.raw)
    # Ctrl+B moves left of the final '!'. The new frame alone is legal; in
    # this draft it exceeds the byte budget by one, even though it is 3 chars.
    terminal.send(b"\x02" + paste(rejected))
    terminal.see(WARNING, start)
    assert captured.empty(), "rejected paste submitted before Enter"

    start = len(terminal.raw)
    terminal.send(typed)
    terminal.see(tail[:-1] + typed + tail[-1:], start)
    quiet = time.monotonic() + .2
    while not terminal.eof and time.monotonic() < quiet:
        terminal.pump(max(0, quiet - time.monotonic()))
    assert not terminal.eof, "chat closed before Enter"
    assert captured.empty(), "typing after rejection submitted before Enter"

    start = len(terminal.raw)
    terminal.send(b"\r")
    terminal.see(REPLY, start)
    assert not captured.empty(), "visible reply without a fixture request"
    user = captured.get_nowait()
    assert user is not None and len(user) == 1 and isinstance(user[0], str), "expected one user message"
    actual = user[0].encode()
    assert actual == expected, f"draft or caret changed (wire bytes {len(actual)}, expected {len(expected)})"
    terminal.quit()
    assert captured.empty(), "unexpected extra request"


def main(binary):
    captured = queue.Queue()
    with tempfile.TemporaryDirectory(prefix="a37-draft-limit-") as tmp:
        root = Path(tmp)
        with http.server.HTTPServer(("127.0.0.1", 0), handler_for(captured)) as server:
            config = root / "config" / "term-llm"
            config.mkdir(parents=True)
            for name in ("cache", "data", "state", "run", "tmp"):
                (root / name).mkdir()
            (config / "config.yaml").write_text(
                "default_provider: ollama\nproviders:\n  ollama:\n    type: openai_compatible\n"
                f"    model: fixture\n    base_url: http://127.0.0.1:{server.server_port}/v1\n",
                encoding="utf-8",
            )
            env = dict(HOME=tmp, TMPDIR=str(root / "tmp"), XDG_CONFIG_HOME=str(config.parent),
                       XDG_DATA_HOME=str(root / "data"), XDG_CACHE_HOME=str(root / "cache"),
                       XDG_STATE_HOME=str(root / "state"), XDG_RUNTIME_DIR=str(root / "run"),
                       PATH="/usr/bin:/bin", LC_ALL="C.UTF-8",
                       TERM="xterm-256color", TERM_LLM_SKIP_UPDATE_CHECK="1")
            argv = [str(binary), "chat", "--no-session", "--provider", "ollama:fixture",
                    "--tools", "none", "--approval", "prompt"]
            pid, fd = pty.fork()
            if pid == 0:
                try:
                    server.server_close()
                    os.chdir(root)
                    fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
                    os.execve(binary, argv, env)
                finally:
                    os._exit(127)

            terminal = Terminal(fd, pid)
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .05},
                                      daemon=True)
            try:
                thread.start()
                exercise(terminal, captured)
            finally:
                terminal.close()
                if thread.ident is not None:
                    server.shutdown()
                    thread.join()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {Path(sys.argv[0]).name} /absolute/path/to/candidate")
    main(Path(sys.argv[1]))

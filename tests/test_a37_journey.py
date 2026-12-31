"""A37 g05: run the same real chat paste journey against one absolute executable."""

import contextlib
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


OPEN, CLOSE = b"\x1b[200~", b"\x1b[201~"
REPLIES = ("A37LargePasteReceipt", "A37FragmentedPasteReceipt")
TIMEOUT = 8
# Remove escape controls before looking for painted text, not styling or OSC titles.
ESCAPE = re.compile(
    rb"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    rb"|\x1b\[[0-?]*[ -/]*[@-~]"
    rb"|\x1b[ -/]*[0-~]"
)


class Fixture(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 3

    def log_message(self, *_):
        pass

    def do_POST(self):
        self.close_connection = True
        with self.server.lock:
            index = len(self.server.posts)
            self.server.posts.append(None)  # count arrival before reading the body
        if self.path != "/v1/chat/completions" or index >= len(REPLIES):
            self.send_error(400)
            return
        try:
            length = int(self.headers["Content-Length"])
            if not 0 < length <= 512 * 1024:
                raise ValueError("fixture request size")
            request = json.loads(self.rfile.read(length))
            users = [m["content"] for m in request["messages"] if m["role"] == "user"]
            latest = users[-1]
            if not isinstance(latest, str):
                raise ValueError("fixture user content")
        except (KeyError, TypeError, ValueError, IndexError, OSError):
            self.send_error(400)
            return
        with self.server.lock:
            self.server.posts[index] = latest.encode("utf-8")
        event = {"choices": [{"index": 0, "delta": {"content": REPLIES[index]},
                              "finish_reason": "stop"}]}
        body = b"data: " + json.dumps(event).encode("ascii") + b"\n\ndata: [DONE]\n\n"
        with contextlib.suppress(BrokenPipeError, ConnectionResetError, TimeoutError):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()


def set_size(fd, cols, rows):
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


class Terminal:
    def __init__(self, fd, pid, server):
        self.fd, self.pid, self.server = fd, pid, server
        self.raw = bytearray()
        self.eof = False
        self.code = None

    def pump(self, timeout, pending=b""):
        """Drain output while writing; a large paste must not deadlock the PTY."""
        reads = [] if self.eof else [self.fd]
        writes = [self.fd] if pending and not self.eof else []
        readable, writable, _ = select.select(reads, writes, [], timeout)
        if readable:
            try:
                data = os.read(self.fd, 65536)
            except BlockingIOError:
                data = None
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                data = b""
            if data is not None:
                self.eof = not data
                self.raw.extend(data)
                assert len(self.raw) <= 1024 * 1024, "fixture PTY output exceeded 1 MiB"
        if writable and not self.eof:
            try:
                return os.write(self.fd, pending)
            except BlockingIOError:
                pass
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                self.eof = True
        return 0

    def alive(self, phase):
        if self.eof:
            raise AssertionError(f"chat closed during {phase} ({len(self.raw)} PTY bytes)")

    def wait_for(self, predicate, phase):
        deadline = time.monotonic() + TIMEOUT
        while not predicate():
            self.alive(phase)
            left = deadline - time.monotonic()
            assert left > 0, f"timed out waiting for {phase} ({len(self.raw)} PTY bytes)"
            self.pump(min(left, .025))

    def send(self, data):
        pending = memoryview(data)
        deadline = time.monotonic() + TIMEOUT
        while pending:
            self.alive("input delivery")
            left = deadline - time.monotonic()
            assert left > 0, "timed out writing to the PTY"
            pending = pending[self.pump(left, pending):]

    def posts(self):
        with self.server.lock:
            return tuple(self.server.posts)

    def quiet_until(self, deadline, count, phase):
        while True:
            self.alive(phase)
            assert len(self.posts()) == count, f"unexpected request before Enter during {phase}"
            left = deadline - time.monotonic()
            if left <= 0:
                return
            self.pump(min(left, .025))

    def quiet(self, duration, count, phase):
        self.quiet_until(time.monotonic() + duration, count, phase)

    def paint(self, offset, *markers):
        encoded = [marker.encode("utf-8") for marker in markers]

        def found():
            plain = ESCAPE.sub(b"", self.raw[offset:])
            return any(marker in plain for marker in encoded)

        self.wait_for(found, f"paint of {' or '.join(markers)}")

    def turn(self, index, expected, end_marker):
        assert len(self.posts()) == index, "request arrived before explicit Enter"
        offset = len(self.raw)
        self.send(b"\r")
        self.wait_for(lambda: len(self.posts()) > index and self.posts()[index] is not None,
                      f"wire request {index + 1}")
        actual = self.posts()[index]
        assert actual == expected, (
            f"turn {index + 1}: expected {len(expected)} wire bytes, got {len(actual)}; "
            f"end marker intact: {actual.endswith(end_marker)}"
        )
        self.paint(offset, REPLIES[index])

    def quit(self):
        self.send(b"/quit\r")
        deadline = time.monotonic() + TIMEOUT
        while self.code is None:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.code = os.waitstatus_to_exitcode(status)
                break
            left = deadline - time.monotonic()
            assert left > 0, "chat did not exit after /quit"
            self.pump(min(left, .025))
        assert self.code == 0, f"/quit exited with status {self.code}"
        assert len(self.posts()) == len(REPLIES), "unexpected extra completion request"

    def close(self):
        if self.code is None:
            try:
                os.killpg(self.pid, signal.SIGKILL)
            except ProcessLookupError:
                # A failing child may not have completed pty.fork's setsid yet.
                with contextlib.suppress(ProcessLookupError):
                    os.kill(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)
        os.close(self.fd)


@contextlib.contextmanager
def chat(executable):
    with tempfile.TemporaryDirectory(prefix="term-llm-a37-") as name, \
            http.server.HTTPServer(("127.0.0.1", 0), Fixture) as server:
        root = Path(name)
        dirs = {key: root / leaf for key, leaf in {
            "HOME": "home", "XDG_CONFIG_HOME": "config", "XDG_DATA_HOME": "data",
            "XDG_CACHE_HOME": "cache", "XDG_STATE_HOME": "state", "XDG_RUNTIME_DIR": "run",
            "TMPDIR": "tmp", "PWD": "work",
        }.items()}
        for path in dirs.values():
            path.mkdir(mode=0o700)
        config = dirs["XDG_CONFIG_HOME"] / "term-llm"
        config.mkdir()
        (config / "config.yaml").write_text(
            "default_provider: ollama\nprovider_discovery: config\nauto_compact: false\n"
            "tools:\n  enabled: []\nskills:\n  enabled: false\n"
            "providers:\n  ollama:\n    type: openai_compatible\n"
            f"    model: fixture\n    base_url: http://127.0.0.1:{server.server_port}/v1\n",
            encoding="utf-8",
        )
        env = {key: str(path) for key, path in dirs.items()}
        env.update(PATH="/usr/bin:/bin", TERM="xterm-256color", LC_ALL="C.UTF-8",
                   TERM_LLM_SKIP_UPDATE_CHECK="1", GIT_CONFIG_NOSYSTEM="1")
        # Go v0.9.170 treats `--tools none` as an unknown tool; the common
        # config above leaves local tools off without a binary-specific argv.
        argv = [executable, "chat", "--no-session", "--provider", "ollama:fixture",
                "--approval", "prompt"]
        server.posts, server.lock = [], threading.Lock()
        pid, fd = pty.fork()
        if pid == 0:
            try:
                server.server_close()
                os.chdir(dirs["PWD"])
                set_size(0, 80, 24)
                os.execve(executable, argv, env)
            finally:
                os._exit(127)
        terminal = Terminal(fd, pid, server)
        thread = threading.Thread(target=server.serve_forever, args=(.025,), daemon=True)
        try:
            os.set_blocking(fd, False)
            thread.start()
            yield terminal
        finally:
            # Best-effort reap on assertion failure; never obscure that failure.
            with contextlib.suppress(OSError):
                terminal.close()
            if thread.ident is not None:
                server.shutdown()
                thread.join()


def journey(executable):
    row = b"0123456789abcdef is a synthetic data row.\n"
    end = b"END_OF_LARGE_PASTE"
    large = row * 1670 + end
    assert len(large) == 70158 and large.count(end) == 1

    with chat(executable) as tty:
        tty.wait_for(lambda: b"\x1b[?1049h" in tty.raw and b"\x1b[?2004h" in tty.raw,
                     "chat alternate screen and bracketed-paste mode")
        tty.paint(0, "Type a message")
        mark = len(tty.raw)
        tty.send(OPEN + large + CLOSE)
        # A collapsed multiline placeholder and the editable raw draft are both valid.
        tty.paint(mark, "Pasted text", "0123456789abcdef", end.decode("ascii"))
        tty.quiet(.2, 0, "large-paste draft")
        tty.turn(0, large, end)

        prefix = b"A37DraftPrefix "
        line1 = b"A37FirstPasteLine\n"
        scalar = "雪".encode("utf-8")
        line2 = b" A37SecondPasteLine"
        suffix = b" A37TypedSuffix"
        mark = len(tty.raw)
        tty.send(prefix)
        tty.paint(mark, "A37DraftPrefix")
        # Give the reader separate opportunities to see each fragment without
        # holding an ordinary ambiguous Escape beyond its keyboard timeout.
        tty.send(OPEN[:3])
        tty.quiet(.005, 1, "split paste opener")
        tty.send(OPEN[3:] + line1)
        now = time.monotonic()
        tty.quiet_until(now + .05, 1, "open paste before resize")
        mark = len(tty.raw)
        set_size(tty.fd, 64, 19)
        tty.paint(mark, "A37DraftPrefix")
        tty.quiet_until(now + 1.25, 1, "1.25-second open paste")

        mark = len(tty.raw)
        tty.send(scalar[:1])
        tty.quiet(.005, 1, "split UTF-8 scalar")
        tty.send(scalar[1:] + line2 + CLOSE[:3])
        tty.quiet(.005, 1, "split paste closer")
        tty.send(CLOSE[3:])
        tty.paint(mark, "A37SecondPasteLine")
        tty.paint(mark, "雪")
        mark = len(tty.raw)
        tty.send(suffix)
        tty.paint(mark, "A37TypedSuffix")
        tty.quiet(.2, 1, "fragmented-paste draft")
        tty.turn(1, prefix + line1 + scalar + line2 + suffix, suffix)

        # Confirm the reply survives a fresh paint before issuing a local command.
        mark = len(tty.raw)
        set_size(tty.fd, 80, 24)
        tty.paint(mark, REPLIES[1])
        tty.quit()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not os.path.isabs(sys.argv[1]):
        raise SystemExit(f"usage: {Path(sys.argv[0]).name} /absolute/executable")
    journey(sys.argv[1])
    print("OK: 70,158 bytes intact; fragmented paste survived pause and resize")

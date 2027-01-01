#!/usr/bin/env python3
"""Exercise bidirectional /model option isolation in one Blood chat PTY.

Run: python3 -B tests/chat/test_model_switch_options.py /absolute/path/to/blood-cli
"""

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
from time import monotonic


ROWS, COLS = 32, 120
CURSOR = re.compile(rb"\x1b\[\d+;\d+H\x1b\[\?25h")
ROW_PAINT = re.compile(rb"\x1b\[(\d+);1H\x1b\[2K")
CSI = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]")
KEYS = {"north": "a40-synthetic-key-north", "south": "a40-synthetic-key-south"}


def sse_answer(answer):
    chunks = (
        {"choices": [{"index": 0, "delta": {"content": answer}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    )
    return b"".join(f"data: {json.dumps(c)}\n\n".encode() for c in chunks) + b"data: [DONE]\n\n"


class Peer(http.server.HTTPServer):
    def __init__(self, name, answers):
        self.name = name
        self.base_path = f"/{name}/gateway/v1"
        self.answers = answers
        self.posts = []
        self.unexpected_request = False
        super().__init__(("127.0.0.1", 0), Handler)

    def handle_error(self, *_):
        # Never emit request or credential material in fixture diagnostics.
        pass

    def yaml(self, omit_usage):
        return (
            f"  {self.name}:\n"
            "    type: openai_compatible\n"
            f"    base_url: http://127.0.0.1:{self.server_port}{self.base_path}\n"
            f"    model: {self.name}-default\n"
            f"    api_key: {KEYS[self.name]}\n"
            f"    no_stream_options: {str(omit_usage).lower()}\n"
            "    headers:\n"
            f"      X-A40-Route: {self.name}-route\n"
            f"      X-A40-Only-{self.name}: {self.name}-option\n"
        )


class Handler(http.server.BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, *_):
        pass

    def do_GET(self):
        self.server.unexpected_request = True
        self.send_error(405)

    def do_POST(self):
        peer = self.server
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if not 0 < length <= 1_000_000:
            peer.unexpected_request = True
            self.send_error(400)
            return
        turn = len(peer.posts)
        peer.posts.append((self.path, self.headers, self.rfile.read(length)))
        if self.path != peer.base_path + "/chat/completions" or turn >= len(peer.answers):
            self.send_error(404)
            return
        answer = sse_answer(peer.answers[turn])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)


class Chat:
    def __init__(self, binary, root, config, env, selector):
        self.output = bytearray()
        self.rows = {}
        self.paint_offset = 0
        self.eof = False
        self.code = None
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            try:
                os.chdir(root)
                fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLS, 0, 0))
                os.execve(binary, [binary, "--config", config, "chat", "--no-session",
                                   "--tools", "none", "-p", selector], env)
            finally:
                os._exit(127)

    def send(self, line):
        pending = memoryview((line + "\r").encode())
        while pending:
            pending = pending[os.write(self.fd, pending):]

    def read(self, wait):
        if not select.select([] if self.eof else [self.fd], [], [], wait)[0]:
            return
        try:
            data = os.read(self.fd, 65536)
        except OSError as error:
            if error.errno != errno.EIO:
                raise
            data = b""
        self.output.extend(data)
        self.eof = not data

    def expect(self, label, footer, answer=""):
        deadline = monotonic() + 10
        while True:
            # Apply changed rows up to each completed editor-cursor paint. An
            # answer delta can paint before the turn ends, so also check idle.
            while cursor := CURSOR.search(self.output, self.paint_offset):
                paint = self.output[self.paint_offset:cursor.start()]
                self.paint_offset = cursor.end()
                bands = list(ROW_PAINT.finditer(paint))
                for i, band in enumerate(bands):
                    end = bands[i + 1].start() if i + 1 < len(bands) else len(paint)
                    self.rows[int(band[1])] = CSI.sub(b"", paint[band.end():end])
                status = self.rows.get(ROWS, b"")
                if (footer.encode() in status and b"Thinking" not in status
                        and b"Responding" not in status
                        and (not answer or any(answer.encode() in r for r in self.rows.values()))):
                    return
            remaining = deadline - monotonic()
            if self.eof or remaining <= 0:
                raise AssertionError(f"{label}: expected completed chat paint")
            self.read(remaining)

    def quit(self):
        self.send("/quit")
        deadline = monotonic() + 5
        while monotonic() < deadline:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.code = os.waitstatus_to_exitcode(status)
                assert self.code == 0, "chat did not exit cleanly"
                while not self.eof and monotonic() < deadline:
                    self.read(min(0.05, max(0, deadline - monotonic())))
                return
            self.read(min(0.05, max(0, deadline - monotonic())))
        raise AssertionError("chat did not exit after /quit")

    def close(self):
        try:
            if self.code is None:
                try:
                    os.killpg(self.pid, signal.SIGKILL)
                except ProcessLookupError:
                    try:
                        os.kill(self.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                os.waitpid(self.pid, 0)
        finally:
            os.close(self.fd)


def check_post(peer, post, model, messages, omit_usage):
    name = peer.name
    other = "south" if name == "north" else "north"
    path, headers, raw = post
    assert path == peer.base_path + "/chat/completions", f"{name}: wrong request prefix"
    assert headers.get_all("Authorization") == [f"Bearer {KEYS[name]}"], f"{name}: wrong auth"
    assert headers.get_all("X-A40-Route") == [f"{name}-route"], f"{name}: wrong route header"
    assert headers.get_all(f"X-A40-Only-{name}") == [f"{name}-option"], f"{name}: missing own header"
    assert headers.get_all(f"X-A40-Only-{other}") is None, f"{name}: foreign header present"
    foreign = (KEYS[other], f"{other}-route", f"{other}-option")
    assert all(mark not in value for mark in foreign for value in headers.values()), f"{name}: foreign header value present"
    assert all(mark.encode() not in raw for mark in (*KEYS.values(), *foreign)), f"{name}: route material leaked in body"
    try:
        body = json.loads(raw)
    except ValueError:
        raise AssertionError(f"{name}: invalid JSON request") from None
    assert isinstance(body, dict), f"{name}: request body is not an object"
    assert body.get("model") == model, f"{name}: wrong wire model"
    assert body.get("stream") is True, f"{name}: missing stream flag"
    if omit_usage:
        assert "stream_options" not in body, f"{name}: inherited foreign usage option"
    else:
        assert body.get("stream_options") == {"include_usage": True}, f"{name}: usage option lost"
    dialogue = body.get("messages")
    assert isinstance(dialogue, list), f"{name}: missing dialogue"
    assert [m for m in dialogue if not isinstance(m, dict) or m.get("role") != "system"] == [
        {"role": role, "content": text} for role, text in messages
    ], f"{name}: dialogue changed or slash command submitted as a turn"


def run(binary):
    prompts = ("First synthetic prompt", "Second synthetic prompt", "Third synthetic prompt")
    answers = ("North initial answer", "South switched answer", "North returned answer")
    models = ("probe:initial", "probe:second", "probe:return")
    with (tempfile.TemporaryDirectory(prefix="a40-options-") as tmp,
          Peer("north", [answers[0], answers[2]]) as north,
          Peer("south", [answers[1]]) as south):
        root = Path(tmp)
        env = {"PATH": "/usr/bin:/bin", "TERM": "xterm-256color", "LC_ALL": "C.UTF-8",
               "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
        for key in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
                    "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR"):
            path = root / key.lower()
            path.mkdir(mode=0o700)
            env[key] = str(path)
        config = root / "config.yaml"
        config.write_text("default_provider: north\nproviders:\n" + north.yaml(False)
                          + south.yaml(True), encoding="utf-8")
        config.chmod(0o600)
        chat = Chat(str(binary), root, str(config), env, f"north:{models[0]}")
        threads = []
        try:
            # Start server threads only after pty.fork().
            for peer in (north, south):
                thread = threading.Thread(target=peer.serve_forever, args=(0.05,), daemon=True)
                thread.start()
                threads.append((peer, thread))
            chat.expect("startup", models[0])
            for i, peer in enumerate((north, south, north)):
                if i:
                    selector = f"{peer.name}:{models[i]}"
                    chat.send(f"/model {selector}")
                    chat.expect(f"switch to {peer.name}", f"Switched model to {selector}")
                chat.send(prompts[i])
                chat.expect(f"turn {i + 1}", models[i], answers[i])
            chat.quit()
            assert all(key.encode() not in chat.output for key in KEYS.values()), "auth leaked to PTY"
        finally:
            chat.close()
            for peer, thread in threads:
                peer.shutdown()
                thread.join()

        assert len(north.posts) == 2 and len(south.posts) == 1, "misrouted or extra inference POST"
        messages = []
        for i, (peer, post) in enumerate(((north, north.posts[0]), (south, south.posts[0]),
                                          (north, north.posts[1]))):
            messages.append(("user", prompts[i]))
            check_post(peer, post, models[i], messages, omit_usage=peer is south)
            messages.append(("assistant", answers[i]))


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(__doc__)
    run(Path(sys.argv[1]).resolve(strict=True))
    print("OK: named compatible routes isolate auth, headers and stream options in both directions")

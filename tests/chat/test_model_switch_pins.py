#!/usr/bin/env python3
"""Blood-only route pin tests: python3 -B tests/chat/test_model_switch_pins.py /absolute/executable."""

from contextlib import contextmanager
import errno
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path

from developer_context_fixture import authored_user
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


FIRST_MODEL = "fixture:start"
ALLOWED_MODEL = "fixture:allowed"
BLOCKED_MODEL = "fixture:not-for-developer"
FIRST = "Remember the blue lantern."
AFTER_DENIAL = "What did I ask you to remember?"
AFTER_SWITCH = "What color was it?"
ANSWERS = {
    FIRST: "I will remember the blue lantern.",
    AFTER_DENIAL: "You asked me to remember the blue lantern.",
    AFTER_SWITCH: "The lantern was blue.",
}
FALLBACK_SYSTEM = "Unselected chat instructions for the pin fixture."
ROWS, COLS = 32, 140
TIMEOUT = 20
ROW = re.compile(rb"\x1b\[(\d+);1H\x1b\[2K")
CSI = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]")
DRAW_END = re.compile(rb"\x1b\[\?25[hl]")


@contextmanager
def provider():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        timeout = 3

        def log_message(self, *_):
            pass

        def do_GET(self):
            requests.append((self.path, None))
            self.send_error(404)

        def do_POST(self):
            size = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(size)) if 0 < size <= 262144 else {}
            requests.append((self.path, body))
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            users = [msg["content"] for msg in body["messages"] if msg["role"] == "user"]
            if len(users) == 1:
                users[0] = authored_user(users[0])
            if not users or users[-1] not in ANSWERS:
                self.send_error(400)
                return
            # Text-only responses: never advertise a request to execute a tool.
            events = [
                {"delta": {"role": "assistant", "content": ANSWERS[users[-1]]}, "finish_reason": None},
                {"delta": {}, "finish_reason": "stop"},
            ]
            stream = "".join(
                "data: " + json.dumps({"choices": [dict(event, index=0)]}) + "\n\n"
                for event in events
            ) + "data: [DONE]\n\n"
            data = stream.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        thread = threading.Thread(target=httpd.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{httpd.server_port}/v1", requests
        finally:
            httpd.shutdown()
            thread.join()


class ChatPTY:
    def __init__(self, binary, root, argv):
        self.status = None
        self.rows = [""] * ROWS
        self.pending = b""
        self.tail = b""
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            try:
                fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLS, 0, 0))
                os.chdir(root)
                env = {
                    "PATH": "/usr/bin:/bin", "TERM": "xterm-256color", "LC_ALL": "C.UTF-8",
                    "HOME": str(root), "XDG_CONFIG_HOME": str(root / "config"),
                    "XDG_DATA_HOME": str(root / "data"), "XDG_STATE_HOME": str(root / "state"),
                    "XDG_CACHE_HOME": str(root / "cache"), "TMPDIR": str(root / "tmp"),
                    "NO_COLOR": "1", "TERM_LLM_SKIP_UPDATE_CHECK": "1",
                }
                os.execve(binary, [str(binary), "chat", *argv], env)
            finally:
                os._exit(127)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        try:
            if self.status is None:
                try:
                    os.killpg(self.pid, signal.SIGKILL)
                except ProcessLookupError:
                    try:
                        os.kill(self.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                _, self.status = os.waitpid(self.pid, 0)
        finally:
            os.close(self.fd)

    def send(self, text):
        data = (text + "\r").encode()
        while data:
            data = data[os.write(self.fd, data):]

    def read(self, deadline):
        left = max(0, deadline - time.monotonic())
        if not select.select([self.fd], [], [], left)[0]:
            return None
        try:
            data = os.read(self.fd, 65536)
        except OSError as exc:
            if exc.errno != errno.EIO:
                raise
            data = b""
        self.tail = (self.tail + data)[-4096:]
        self.pending += data
        frames = DRAW_END.split(self.pending)
        self.pending = frames.pop()
        for frame in frames:
            marks = list(ROW.finditer(frame))
            for match, following in zip(marks, [*marks[1:], None]):
                end = following.start() if following else len(frame)
                row = int(match[1]) - 1
                if 0 <= row < ROWS:
                    self.rows[row] = CSI.sub(b"", frame[match.end():end]).decode(errors="replace")
        return data

    def expect(self, text, *, footer=False):
        deadline = time.monotonic() + TIMEOUT
        while True:
            status = self.rows[-1]
            visible = status if footer else "\n".join(self.rows[:-1])
            if status and not re.search(r"\b(Thinking|Responding)\b", status) and text in visible:
                return
            if time.monotonic() >= deadline or not self.read(deadline):
                raise AssertionError((text, "\n".join(self.rows), self.tail.decode(errors="replace")))

    def turn(self, prompt):
        self.send(prompt)
        self.expect(ANSWERS[prompt])

    def quit(self):
        self.send("/quit")
        deadline = time.monotonic() + TIMEOUT
        while time.monotonic() < deadline:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.status = status
                assert os.waitstatus_to_exitcode(status) == 0, self.tail.decode(errors="replace")
                return
            self.read(min(deadline, time.monotonic() + 0.05))
        raise AssertionError(("/quit did not exit", self.tail.decode(errors="replace")))


def make_config(root, first_url, other_url):
    cfg = root / "config" / "term-llm"
    cfg.mkdir(parents=True)
    for name in ("data", "state", "cache", "tmp"):
        (root / name).mkdir()
    (cfg / "config.yaml").write_text(f"""\
default_provider: ollama
provider_discovery: config
providers:
  ollama:
    type: openai_compatible
    model: {FIRST_MODEL}
    base_url: {first_url}
  other:
    type: openai_compatible
    model: {ALLOWED_MODEL}
    base_url: {other_url}
    allowed_models: ["{ALLOWED_MODEL}", "{BLOCKED_MODEL}"]
chat:
  instructions: {FALLBACK_SYSTEM}
skills:
  enabled: false
lifecycle:
  enabled: false
agents:
  preferences:
    developer:
      allowed_models: ["ollama:{FIRST_MODEL}", "other:{ALLOWED_MODEL}"]
""", encoding="utf-8")


def check(binary, *, children):
    with tempfile.TemporaryDirectory(prefix="pins-") as directory, provider() as first, provider() as other:
        root = Path(directory).resolve()
        first_url, first_requests = first
        other_url, other_requests = other
        make_config(root, first_url, other_url)
        tools = "spawn_agent" if children else "none"
        with ChatPTY(binary, root, ["--no-session", "--tools", tools, "-p", f"ollama:{FIRST_MODEL}", "@developer"]) as chat:
            chat.expect("No messages yet.")
            chat.turn(FIRST)
            assert len(first_requests) == 1 and not other_requests, (first_requests, other_requests)

            # The target provider admits both IDs, but only one is allowed by the
            # agent. With spawn_agent enabled even that allowed route must be pinned.
            rejected = ALLOWED_MODEL if children else BLOCKED_MODEL
            chat.send(f"/model other:{rejected}")
            denial = "local agent tools enabled" if children else "agent model is not permitted by allowed_models"
            chat.expect(denial, footer=True)
            assert len(first_requests) == 1 and not other_requests, (first_requests, other_requests)
            chat.turn(AFTER_DENIAL)
            assert len(first_requests) == 2 and not other_requests, (first_requests, other_requests)

            if not children:
                chat.send(f"/model other:{ALLOWED_MODEL}")
                chat.expect(f"Switched model to other:{ALLOWED_MODEL}", footer=True)
                assert len(first_requests) == 2 and not other_requests, (first_requests, other_requests)
                chat.turn(AFTER_SWITCH)
            chat.quit()

        posts = first_requests + other_requests
        assert len(first_requests) == 2 and len(other_requests) == (0 if children else 1), posts
        assert all(path == "/v1/chat/completions" for path, _ in posts), posts
        expected = []
        systems = []
        prompts = [FIRST, AFTER_DENIAL] if children else [FIRST, AFTER_DENIAL, AFTER_SWITCH]
        models = [FIRST_MODEL, FIRST_MODEL] if children else [FIRST_MODEL, FIRST_MODEL, ALLOWED_MODEL]
        for (_, body), model, prompt in zip(posts, models, prompts):
            assert body["model"] == model, body
            messages = body["messages"]
            system, = [m["content"] for m in messages if m["role"] == "system"]
            systems.append(system)
            if not expected:
                first_user, = (m["content"] for m in messages if m["role"] == "user")
                assert authored_user(first_user) == prompt, first_user
                expected.append(("user", first_user))
            else:
                expected.append(("user", prompt))
            assert [(m["role"], m["content"]) for m in messages if m["role"] != "system"] == expected, messages
            functions = {tool["function"]["name"] for tool in body.get("tools", [])}
            assert ("spawn_agent" in functions) == children, functions
            expected.append(("assistant", ANSWERS[prompt]))
        assert all(system == systems[0] for system in systems), systems
        assert "You are a developer agent" in systems[0] and FALLBACK_SYSTEM not in systems[0], systems[0]


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/executable")
    binary = Path(sys.argv[1]).resolve(strict=True)
    check(binary, children=False)
    check(binary, children=True)
    print("OK: live switches preserve the agent model allowlist and the native child route pin")

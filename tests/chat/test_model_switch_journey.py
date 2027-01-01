"""A40 g06: switch between two Ollama routes in one real chat PTY."""

from contextlib import contextmanager, suppress
import errno
import fcntl
from http.server import BaseHTTPRequestHandler, HTTPServer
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


NATIVE = "/api/chat"
COMPAT = "/v1/chat/completions"
FIRST = "fixture-first"
TARGET = "fixture-selected"
OTHER_DEFAULT = "fixture-other-default"
PROMPTS = ("A40 first synthetic question", "A40 second synthetic question")
ANSWERS = ("A40FirstRouteReceipt", "A40NamedRouteReceipt")
SELECTOR = f"other:{TARGET}"
TIMEOUT = 10
COLUMNS = 140
ESCAPE = re.compile(
    rb"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"
    rb"|\x1b[P^_X][^\x1b]*\x1b\\"
    rb"|\x1b\[[0-?]*[ -/]*[@-~]"
    rb"|\x1b[ -/]*[0-~]"
)


def json_bytes(obj):
    return json.dumps(obj).encode("ascii")


def inference_reply(endpoint, model, answer):
    if endpoint == NATIVE:
        first = {"model": model, "message": {"role": "assistant", "content": answer},
                 "done": False}
        last = {"model": model, "message": {"role": "assistant", "content": ""},
                "done": True, "done_reason": "stop", "prompt_eval_count": 12, "eval_count": 4}
        return "application/x-ndjson", json_bytes(first) + b"\n" + json_bytes(last) + b"\n"

    header = {"id": "a40-fixture", "model": model, "object": "chat.completion.chunk"}
    first = dict(header, choices=[{"index": 0, "finish_reason": None,
                                   "delta": {"role": "assistant", "content": answer}}])
    last = dict(header, choices=[{"index": 0, "finish_reason": "stop", "delta": {}}])
    return "text/event-stream", (b"data: " + json_bytes(first) + b"\n\ndata: "
                                 + json_bytes(last) + b"\n\ndata: [DONE]\n\n")


class OllamaFixture(BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, *_):
        pass

    def reply(self, mime, body):
        with suppress(ConnectionError, TimeoutError):
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def reply_json(self, obj):
        self.reply("application/json", json_bytes(obj))

    def do_GET(self):
        models = self.server.models
        if self.path == "/api/tags":
            self.reply_json({"models": [{"name": m, "model": m,
                                         "capabilities": ["completion"], "details": {}}
                                        for m in models]})
        elif self.path == "/v1/models":
            self.reply_json({"object": "list", "data": [{"id": m, "object": "model"}
                                                       for m in models]})
        else:
            self.send_error(404)

    def do_CONNECT(self):
        # The fixture is also the child's fail-closed environment proxy.
        self.send_error(403)

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", ""))
            raw = self.rfile.read(length) if 0 < length <= 1024 * 1024 else b""
            body = json.loads(raw) if len(raw) == length else None
        except (ValueError, OSError):
            body = None
        if self.path == "/api/show":
            self.reply_json({"capabilities": ["completion"], "model_info": {}, "details": {}})
            return
        with self.server.lock:
            self.server.posts.append((self.path, body))
            fail = self.server.fail_first and len(self.server.posts) == 1
        if self.path not in (NATIVE, COMPAT):
            self.send_error(404)
            return
        if fail:
            self.send_error(503)
            return
        self.reply(*inference_reply(self.path, self.server.models[0], self.server.answer))


class Route(HTTPServer):
    def __init__(self, models, answer, *, fail_first=False):
        super().__init__(("127.0.0.1", 0), OllamaFixture)
        self.models = models
        self.answer = answer
        self.fail_first = fail_first
        self.posts = []
        self.lock = threading.Lock()
        self.base = f"http://127.0.0.1:{self.server_port}"

    def requests(self):
        with self.lock:
            return tuple(self.posts)

    @contextmanager
    def listening(self):
        thread = threading.Thread(target=self.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield
        finally:
            self.shutdown()
            thread.join()


def check_request(requests, model, dialogue):
    assert len(requests) == 1, f"{model}: expected one inference, saw {len(requests)} POSTs"
    endpoint, body = requests[0]
    assert endpoint in (NATIVE, COMPAT), f"{model}: unexpected POST endpoint"
    assert isinstance(body, dict), f"{model}: missing inference JSON object"
    assert body.get("model") == model, f"{model}: incorrect model on the wire"
    assert body.get("stream") is True, f"{model}: expected streaming inference"
    messages = body.get("messages")
    assert isinstance(messages, list), f"{model}: missing message list"
    actual = []
    for message in messages:
        assert isinstance(message, dict), f"{model}: malformed message"
        role = message.get("role")
        if role not in ("user", "assistant"):
            continue
        content = message.get("content")
        if isinstance(content, list):
            assert all(isinstance(part, dict) and part.get("type") == "text"
                       and isinstance(part.get("text"), str) for part in content), (
                f"{model}: expected text-only dialogue"
            )
            content = "".join(part["text"] for part in content)
        actual.append((role, content))
    assert actual == dialogue, f"{model}: dialogue was changed, dropped, or included a slash turn"


def set_size(fd, rows):
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, COLUMNS, 0, 0))


class Terminal:
    def __init__(self, pid, fd):
        self.pid, self.fd = pid, fd
        self.raw = bytearray()
        self.eof = False
        self.reaped = False

    def pump(self, timeout, pending=b""):
        readers = [] if self.eof else [self.fd]
        writers = [self.fd] if pending and not self.eof else []
        readable, writable, _ = select.select(readers, writers, [], timeout)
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
                assert len(self.raw) <= 1024 * 1024, "chat output exceeded 1 MiB"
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

    def paint(self, offset, *markers):
        required = [marker.encode("ascii") for marker in markers]
        deadline = time.monotonic() + TIMEOUT
        while True:
            visible = ESCAPE.sub(b"", self.raw[offset:])
            if all(marker in visible for marker in required):
                return
            remaining = deadline - time.monotonic()
            assert not self.eof and remaining > 0, f"chat did not render {' + '.join(markers)}"
            self.pump(remaining)

    def send(self, text):
        remaining = memoryview(text.encode("ascii"))
        deadline = time.monotonic() + TIMEOUT
        while remaining:
            left = deadline - time.monotonic()
            assert not self.eof and left > 0, "chat stopped accepting PTY input"
            remaining = remaining[self.pump(left, remaining):]

    def drain_repaint(self):
        # Coalesce pending paints from the completed HTTP stream before sending
        # another command. This is synchronization, not a latency assertion.
        deadline = time.monotonic() + TIMEOUT
        while True:
            before = len(self.raw)
            left = deadline - time.monotonic()
            assert not self.eof and left > 0, "chat did not settle between turns"
            self.pump(min(left, 0.2))
            if len(self.raw) == before and not self.eof:
                return

    def answer(self, offset, answer, rows):
        self.paint(offset, answer)
        self.drain_repaint()
        # Require a fresh screen paint with the retained reply and blank editor,
        # not just one transient partial delta or a matching OSC title.
        offset = len(self.raw)
        set_size(self.fd, rows)
        self.paint(offset, answer, "Type a message")

    def quit(self):
        self.send("/quit\r")
        deadline = time.monotonic() + TIMEOUT
        while True:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.reaped = True
                exit_code = os.waitstatus_to_exitcode(status)
                assert exit_code == 0, f"/quit exited with status {exit_code}"
                return
            left = deadline - time.monotonic()
            assert left > 0, "chat did not exit after /quit"
            self.pump(min(left, .05))

    def close(self):
        try:
            if not self.reaped:
                try:
                    os.killpg(self.pid, signal.SIGKILL)
                except ProcessLookupError:
                    with suppress(ProcessLookupError):
                        os.kill(self.pid, signal.SIGKILL)
                os.waitpid(self.pid, 0)
        finally:
            os.close(self.fd)


@contextmanager
def chat(executable, root, first, other, *, session_db=None, resume=None):
    env = {key: str(root / leaf) for key, leaf in {
        "HOME": "home", "XDG_CONFIG_HOME": "config", "XDG_DATA_HOME": "data",
        "XDG_CACHE_HOME": "cache", "XDG_STATE_HOME": "state", "XDG_RUNTIME_DIR": "run",
        "XDG_CONFIG_DIRS": "system-config", "XDG_DATA_DIRS": "system-data",
        "TMPDIR": "tmp", "PWD": "work",
    }.items()}
    for directory in env.values():
        Path(directory).mkdir(mode=0o700)
    env.update(PATH="/usr/bin:/bin", TERM="xterm-256color", LC_ALL="C.UTF-8",
               GIT_CONFIG_NOSYSTEM="1", TERM_LLM_SKIP_UPDATE_CHECK="1",
               NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
    for proxy in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env[proxy] = env[proxy.lower()] = first.base
    config = Path(env["XDG_CONFIG_HOME"]) / "term-llm"
    config.mkdir()
    (config / "config.yaml").write_text(
        f"""default_provider: ollama
provider_discovery: config
auto_compact: false
tools:
  enabled: []
skills:
  enabled: false
lifecycle:
  enabled: false
agents:
  use_builtin: false
providers:
  ollama:
    type: ollama
    model: {FIRST}
    base_url: {first.base}/
  other:
    type: ollama
    model: {OTHER_DEFAULT}
    base_url: {other.base}/
""",
        encoding="utf-8",
    )
    history = ["--no-session"] if session_db is None else ["--session-db", str(session_db)]
    argv = [executable, "chat", *history, "-p", f"ollama:{FIRST}"]
    if resume is not None:
        argv.append(f"--resume={resume}")
    pid, fd = pty.fork()
    if pid == 0:
        try:
            first.server_close()
            other.server_close()
            os.chdir(env["PWD"])
            set_size(0, 38)
            os.execve(executable, argv, env)
        finally:
            os._exit(127)
    terminal = Terminal(pid, fd)
    try:
        os.set_blocking(fd, False)
        # Fork before starting either fixture thread.
        with first.listening(), other.listening():
            yield terminal
    finally:
        terminal.close()


def journey(executable):
    dialogue = [("user", PROMPTS[0])]
    with tempfile.TemporaryDirectory(prefix="term-llm-a40-", dir="/tmp") as temp, \
            Route((FIRST,), ANSWERS[0]) as first, \
            Route((TARGET, OTHER_DEFAULT), ANSWERS[1]) as other:
        assert first.server_port != other.server_port
        with chat(executable, Path(temp), first, other) as tty:
            tty.paint(0, "Type a message")
            offset = len(tty.raw)
            tty.send(PROMPTS[0] + "\r")
            tty.answer(offset, ANSWERS[0], 39)
            check_request(first.requests(), FIRST, dialogue)
            assert not other.requests(), "named route received an inference before selection"

            offset = len(tty.raw)
            tty.send(f"/model {SELECTOR}\r")
            tty.paint(offset, f"Switched model to {SELECTOR}")
            assert len(first.requests()) == 1 and not other.requests(), (
                "/model must not submit an inference"
            )

            offset = len(tty.raw)
            tty.send(PROMPTS[1] + "\r")
            tty.answer(offset, ANSWERS[1], 40)
            tty.quit()

        check_request(first.requests(), FIRST, dialogue)
        check_request(other.requests(), TARGET,
                      dialogue + [("assistant", ANSWERS[0]), ("user", PROMPTS[1])])


if __name__ == "__main__":
    if len(sys.argv) != 2 or not os.path.isabs(sys.argv[1]):
        raise SystemExit("usage: test_model_switch_journey.py /absolute/executable")
    journey(sys.argv[1])
    print("OK: one live PTY switched Ollama ports and retained the first dialogue")

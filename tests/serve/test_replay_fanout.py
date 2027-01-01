"""Exercise the Blood web replay subscriber cap on real, gated SSE connections."""

from contextlib import ExitStack, contextmanager
import http.client
import http.server
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time


HOST = "127.0.0.1"
MOUNT = "/rejoin-fanout"
RESPONSES = "/v1/responses"
MODEL = "tiny"
PROMPT = "A50 fanout fixture"
DELTA = "response.output_text.delta"
PIECES = ("first ", "second ", "third")
LIMIT = 64 * 1024
REQUEST_TIMEOUT = 5


def encode(value):
    return json.dumps(value).encode("utf-8")


def chunk(text):
    return b"data: " + encode({
        "id": "chatcmpl-fanout", "object": "chat.completion.chunk", "model": MODEL,
        "choices": [{"index": 0, "delta": {} if text is None else {"content": text},
                     "finish_reason": "stop" if text is None else None}],
    }) + b"\n\n"


class Provider(http.server.BaseHTTPRequestHandler):
    timeout = REQUEST_TIMEOUT

    def log_message(self, *_args):
        pass

    def begin(self, mime, size):
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(size))
        self.end_headers()

    def do_GET(self):
        if self.path != "/v1/models":
            self.send_error(404)
            return
        body = encode({"object": "list", "data": [{"id": MODEL, "object": "model"}]})
        self.begin("application/json", len(body))
        self.wfile.write(body)

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length", ""))
            body = json.loads(self.rfile.read(n)) if 0 < n <= LIMIT else None
        except (OSError, ValueError):
            body = None
        with self.server.post_lock:
            self.server.posts.append((self.path, body))
            first_request = len(self.server.posts) == 1
        if not first_request:
            self.send_error(409)
            return
        if (self.path != "/v1/chat/completions" or not isinstance(body, dict)
                or body.get("model") != MODEL or body.get("stream") is not True):
            self.send_error(400)
            return
        a, b, c = map(chunk, PIECES)
        c += chunk(None) + b"data: [DONE]\n\n"
        self.begin("text/event-stream", len(a) + len(b) + len(c))
        for gate, part in ((None, a), (self.server.allow_second, b), (self.server.allow_finish, c)):
            if gate is not None and not gate.wait(timeout=30):
                return
            try:
                self.wfile.write(part)
                self.wfile.flush()
            except OSError:
                return


@contextmanager
def request(port, path, payload=None, *, sid=None, timeout=REQUEST_TIMEOUT):
    conn = http.client.HTTPConnection(HOST, port, timeout=timeout)
    headers = {"X-Term-LLM-UI-Version": "fixture"}
    if sid is not None:
        headers["X-Term-LLM-Session-ID"] = sid
    if payload is not None:
        headers["Content-Type"] = "application/json"
    try:
        conn.request("GET" if payload is None else "POST", MOUNT + path,
                     None if payload is None else encode(payload), headers)
        with conn.getresponse() as response:
            yield conn, response
    finally:
        conn.close()


def wait_ready(child, port):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        assert child.poll() is None, f"serve web exited with status {child.returncode}"
        try:
            with request(port, "/v1/models", timeout=0.25) as (_, response):
                if response.status == 200:
                    response.read(LIMIT + 1)
                    return
        except (OSError, http.client.HTTPException):
            pass
        time.sleep(0.025)
    raise AssertionError("serve web did not become ready under the requested base path")


def payload(text, client):
    return {"stream": True, "agent": "", "client_message_id": client, "input": [
        {"type": "message", "role": "user", "client_message_id": client, "content": text},
    ]}


def assert_sse(response):
    assert response.status == 200, response.status
    assert response.getheader("Content-Type", "").split(";", 1)[0] == "text/event-stream"


def assert_attach(response, through):
    assert_sse(response)
    assert response.getheader("X-Term-LLM-Response-Status") == "in_progress"
    assert response.getheader("X-Term-LLM-Replay-Through") == str(through)


def sse(response):
    fields = {}
    for _ in range(512):
        line = response.readline(LIMIT + 1)
        assert len(line) <= LIMIT, "oversized SSE line"
        if not line:
            assert not fields, "EOF in SSE frame"
            return
        line = line.rstrip(b"\r\n")
        if line.startswith(b":"):
            continue
        if line:
            key, value = line.split(b":", 1)
            assert key not in fields, "duplicate SSE field"
            fields[key] = value.removeprefix(b" ")
            continue
        if not fields:
            continue
        data = fields[b"data"]
        if data == b"[DONE]":
            assert b"id" not in fields, "DONE must not advance the cursor"
            yield None
        else:
            event = json.loads(data)
            assert fields[b"event"].decode() == event["type"], event
            assert int(fields[b"id"]) == event["sequence_number"], event
            assert event["run_epoch"] == 1, event
            yield event
        fields.clear()
    raise AssertionError("too many SSE lines for the three-chunk fixture")


def read_delta(events, piece):
    prefix = []
    for event in events:
        assert event is not None, f"early DONE before {piece!r}"
        prefix.append(event)
        if event["type"] == DELTA:
            assert event["delta"] == piece, event
            return prefix
    raise AssertionError(f"no delta {piece!r} before EOF")


def finish(events):
    frames = list(events)
    assert frames and frames[-1] is None and frames.count(None) == 1, frames
    return frames[:-1]


def assert_rejected(port, route, status, **kwargs):
    with request(port, route, **kwargs) as (_, response):
        assert response.status == status, f"expected {status} for {route}, got {response.status}"
        assert len(response.read(LIMIT + 1)) <= LIMIT


def attach_after_detach(stack, port, route, sid):
    # A FIN can arrive just after the first attach attempt is serviced. Each
    # retry uses a fresh connection and only the expected overload is retried.
    deadline = time.monotonic() + REQUEST_TIMEOUT
    while (remaining := deadline - time.monotonic()) > 0:
        with ExitStack() as attempt:
            _, response = attempt.enter_context(request(port, route, sid=sid, timeout=remaining))
            if response.status == 200:
                stack.enter_context(attempt.pop_all())
                return response
            assert response.status == 503, f"replacement attach returned {response.status}"
            assert len(response.read(LIMIT + 1)) <= LIMIT
    raise AssertionError("closing one subscriber did not release a slot")


def exercise(child, port, upstream):
    wait_ready(child, port)
    with ExitStack() as clients:
        _, original = clients.enter_context(request(port, RESPONSES, payload(PROMPT, "fanout-original")))
        assert_sse(original)
        sid, rid = original.getheader("X-Session-ID"), original.getheader("X-Response-ID")
        assert sid and rid, "original SSE is missing session or response identity"
        original_events = sse(original)
        first = read_delta(original_events, PIECES[0])
        seq_a = first[-1]["sequence_number"]
        route = f"{RESPONSES}/{rid}/events?after="

        _, from_zero = clients.enter_context(request(port, route + "0", sid=sid))
        assert_attach(from_zero, seq_a)
        zero_events = sse(from_zero)
        replay_a = read_delta(zero_events, PIECES[0])
        assert replay_a == first
        drop_conn, from_a = clients.enter_context(request(port, route + str(seq_a), sid=sid))
        assert_attach(from_a, seq_a)
        after_a_events = sse(from_a)

        upstream.allow_second.set()
        second = read_delta(original_events, PIECES[1])
        seq_b = second[-1]["sequence_number"]
        assert seq_b > seq_a
        assert read_delta(zero_events, PIECES[1]) == second
        assert read_delta(after_a_events, PIECES[1]) == second

        _, fourth = clients.enter_context(request(port, route + str(seq_b), sid=sid))
        assert_attach(fourth, seq_b)
        assert_rejected(port, route + "0", 503, sid=sid)
        assert_rejected(port, RESPONSES, 409, payload=payload("must not run", "fanout-unrelated"))

        from_a.close()
        drop_conn.close()
        replacement = attach_after_detach(clients, port, route + str(seq_b), sid)
        assert_attach(replacement, seq_b)
        assert_rejected(port, route + "0", 503, sid=sid)

        upstream.allow_finish.set()
        suffix = finish(original_events)
        assert [event["delta"] for event in suffix if event["type"] == DELTA] == [PIECES[2]], suffix
        terminal, = [event for event in suffix if event["type"] == "response.completed"]
        assert terminal == suffix[-1] and terminal["response"]["id"] == rid, terminal
        assert all(event["sequence_number"] > seq_b for event in suffix), suffix
        assert finish(zero_events) == suffix
        assert finish(sse(fourth)) == suffix
        assert finish(sse(replacement)) == suffix

        with request(port, f"{RESPONSES}/{rid}", sid=sid) as (_, response):
            assert response.status == 200, response.status
            state = json.loads(response.read(LIMIT + 1))
        assert state["id"] == rid and state["session_id"] == sid and state["status"] == "completed", state
        assert state["last_sequence_number"] == terminal["sequence_number"], state

    with upstream.post_lock:
        (path, body), = upstream.posts
    assert path == "/v1/chat/completions", path
    assert [msg["content"] for msg in body["messages"] if msg["role"] == "user"] == [PROMPT], body
    assert child.poll() is None, f"serve web exited with status {child.returncode}"


def run(executable):
    with tempfile.TemporaryDirectory(prefix="a50-fanout-") as tmp:
        root = Path(tmp).resolve()
        dirs = {"HOME": "home", "XDG_CONFIG_HOME": "config", "XDG_CACHE_HOME": "cache",
                "XDG_DATA_HOME": "data", "XDG_RUNTIME_DIR": "runtime", "XDG_STATE_HOME": "state",
                "TMPDIR": "tmp", "PATH": "empty-bin"}
        for directory in (*dirs.values(), "work"):
            (root / directory).mkdir(mode=0o700)
        env = {key: str(root / directory) for key, directory in dirs.items()}
        env.update(TERM_LLM_SKIP_UPDATE_CHECK="1", TERM="dumb", LC_ALL="C.UTF-8")
        config = root / dirs["XDG_CONFIG_HOME"] / "term-llm" / "config.yaml"
        config.parent.mkdir(mode=0o700)
        with http.server.ThreadingHTTPServer((HOST, 0), Provider) as upstream:
            upstream.posts = []
            upstream.post_lock = threading.Lock()
            upstream.allow_second = threading.Event()
            upstream.allow_finish = threading.Event()
            config.write_text(
                "serve:\n  projects:\n    enabled: false\n"
                "default_provider: ollama\nproviders:\n  ollama:\n"
                f"    type: openai_compatible\n    model: {MODEL}\n"
                f"    base_url: http://{HOST}:{upstream.server_port}/v1\n",
                encoding="utf-8",
            )
            with socket.socket() as reserve:
                reserve.bind((HOST, 0))
                port = reserve.getsockname()[1]
            argv = [executable, "serve", "web", "--no-auth", "--port", str(port), "--base-path", MOUNT]
            thread = threading.Thread(target=upstream.serve_forever, args=(0.05,), daemon=True)
            thread.start()
            try:
                with subprocess.Popen(argv, cwd=root / "work", env=env, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as child:
                    try:
                        exercise(child, port, upstream)
                    finally:
                        upstream.allow_second.set()
                        upstream.allow_finish.set()
                        if child.poll() is None:
                            child.terminate()
                            try:
                                child.wait(timeout=3)
                            except subprocess.TimeoutExpired:
                                child.kill()
                                child.wait(timeout=3)
            finally:
                upstream.shutdown()
                thread.join(timeout=2)
                assert not thread.is_alive(), "loopback provider did not stop"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not os.path.isabs(sys.argv[1]):
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    run(sys.argv[1])
    print("OK: independent SSE cursors, four-subscriber cap, reattach, and one completion")

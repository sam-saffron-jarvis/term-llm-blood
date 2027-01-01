"""Exercise the same headless Chat Completions journey against either CLI."""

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
MODEL = "tiny"
MOUNT = "/audit"
CHAT = "/v1/chat/completions"
MODELS = "/v1/models"
LIMIT = 64 * 1024
JSON_PROMPT = 'A49 JSON "request"'
SSE_PROMPT = "A49 SSE\nrequest"
REPLIES = {
    JSON_PROMPT: ("JSON fixture ", 'reply with "quotes"'),
    SSE_PROMPT: ("SSE fixture ", "reply on\ntwo lines"),
}


def encode(value):
    return json.dumps(value).encode("utf-8")


class Upstream(http.server.BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, *_args):
        pass

    def reply(self, content_type, body):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != MODELS:
            self.send_error(404)
            return
        self.reply("application/json", encode({"object": "list", "data": [
            {"id": MODEL, "object": "model", "created": 0, "owned_by": "fixture"},
        ]}))

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length", ""))
            body = json.loads(self.rfile.read(size)) if 0 < size <= LIMIT else None
        except (OSError, ValueError):
            body = None
        self.server.posts.append((self.path, body))
        if self.path != CHAT:
            self.send_error(404)
            return
        if not isinstance(body, dict) or body.get("model") != MODEL or body.get("stream") is not True:
            self.send_error(400)
            return
        messages = body.get("messages")
        if not isinstance(messages, list) or not all(isinstance(item, dict) for item in messages):
            self.send_error(400)
            return
        user_text = [item.get("content") for item in messages if item.get("role") == "user"]
        if len(user_text) != 1 or not isinstance(user_text[0], str) or user_text[0] not in REPLIES:
            self.send_error(400)
            return
        first, second = REPLIES[user_text[0]]
        chunks = (
            ({"role": "assistant", "content": first}, None),
            ({"content": second}, None),
            ({}, "stop"),
        )
        frames = [b"data: " + encode({
            "id": "fixture-upstream", "object": "chat.completion.chunk", "created": 1,
            "model": MODEL, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }) + b"\n\n" for delta, finish in chunks]
        self.reply("text/event-stream", b"".join(frames) + b"data: [DONE]\n\n")


def request(port, route, payload=None, timeout=5):
    conn = http.client.HTTPConnection(HOST, port, timeout=timeout)
    try:
        headers = {"Connection": "close"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        conn.request("GET" if payload is None else "POST", MOUNT + route,
                     None if payload is None else encode(payload), headers)
        with conn.getresponse() as response:
            body = response.read(LIMIT + 1)
            assert len(body) <= LIMIT, f"oversized response for {route}"
            mime = response.getheader("Content-Type", "").split(";", 1)[0]
            return response.status, mime, body
    finally:
        conn.close()


def assert_running(child):
    code = child.poll()
    assert code is None, f"serve api exited prematurely (status {code})"


def wait_ready(child, port):
    deadline = time.monotonic() + 8
    last_status = None
    while time.monotonic() < deadline:
        assert_running(child)
        try:
            last_status, _, body = request(port, "/healthz", timeout=0.25)
        except (OSError, http.client.HTTPException):
            pass
        else:
            if last_status == 200:
                assert json.loads(body).get("status") == "ok", body
                assert_running(child)
                return
        time.sleep(0.05)
    assert_running(child)
    raise AssertionError(f"prefixed healthz never became ready (last status {last_status})")


def assert_json(body):
    response = json.loads(body)
    assert response["object"] == "chat.completion" and response["model"] == MODEL, response
    choice, = response["choices"]
    assert choice["index"] == 0 and choice["finish_reason"] == "stop", choice
    message = choice["message"]
    assert message["role"] == "assistant" and message["content"] == "".join(REPLIES[JSON_PROMPT]), message


def assert_sse(body):
    frames = body.replace(b"\r\n", b"\n").split(b"\n\n")
    assert frames.pop() == b"", "unterminated SSE frame"
    data = []
    for frame in frames:
        lines = [line for line in frame.split(b"\n") if line.startswith(b"data:")]
        if lines:
            data.append(b"\n".join(line[5:].removeprefix(b" ") for line in lines))
    assert data and data[-1] == b"[DONE]" and data.count(b"[DONE]") == 1, data
    assert len(data) >= 3, data
    text = []
    assistant = False
    for index, event in enumerate(data[:-1]):
        chunk = json.loads(event)
        assert "error" not in chunk and chunk["object"] == "chat.completion.chunk", chunk
        assert chunk["model"] == MODEL, chunk
        choice, = chunk["choices"]
        assert choice["index"] == 0, choice
        delta = choice["delta"]
        if index == len(data) - 2:
            assert choice["finish_reason"] == "stop" and delta == {}, choice
        else:
            assert choice.get("finish_reason") is None, choice
            if "role" in delta:
                assert delta["role"] == "assistant", delta
                assistant = True
            if "content" in delta:
                assert assistant, delta
                text.append(delta["content"])
    assert assistant and "".join(text) == "".join(REPLIES[SSE_PROMPT]), text


def exercise(child, port, upstream):
    wait_ready(child, port)
    status, mime, body = request(port, MODELS)
    assert (status, mime) == (200, "application/json"), (status, mime, body)
    assert any(item.get("id") == MODEL for item in json.loads(body)["data"]), body
    status, _, body = request(port, "/")
    assert status == 404, (status, body)

    for prompt, stream, expected_mime, check in (
        (JSON_PROMPT, False, "application/json", assert_json),
        (SSE_PROMPT, True, "text/event-stream", assert_sse),
    ):
        payload = {"model": MODEL, "stream": stream, "messages": [{"role": "user", "content": prompt}]}
        status, mime, body = request(port, CHAT, payload)
        assert (status, mime) == (200, expected_mime), (status, mime, body)
        check(body)

    assert [route for route, _ in upstream.posts] == [CHAT, CHAT], upstream.posts
    for (_, body), prompt in zip(upstream.posts, (JSON_PROMPT, SSE_PROMPT)):
        assert body["model"] == MODEL and body["stream"] is True, body
        assert [item.get("content") for item in body["messages"] if item.get("role") == "user"] == [prompt], body
    assert_running(child)


def journey(executable):
    with tempfile.TemporaryDirectory(prefix="a49-journey-") as tmp:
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
        with http.server.HTTPServer((HOST, 0), Upstream) as upstream:
            upstream.posts = []
            config.write_text(
                "default_provider: ollama\nproviders:\n  ollama:\n"
                f"    type: openai_compatible\n    model: {MODEL}\n"
                f"    base_url: http://{HOST}:{upstream.server_port}/v1\n",
                encoding="utf-8",
            )
            with socket.socket() as reserve:
                reserve.bind((HOST, 0))
                port = reserve.getsockname()[1]
            argv = [executable, "serve", "api", "--no-auth",
                    "--base-path", MOUNT, "--port", str(port)]
            thread = threading.Thread(target=upstream.serve_forever, args=(0.05,), daemon=True)
            thread.start()
            try:
                with subprocess.Popen(argv, cwd=root / "work", env=env, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as child:
                    try:
                        exercise(child, port, upstream)
                    except (OSError, http.client.HTTPException) as exc:
                        assert_running(child)
                        raise AssertionError(f"serve api request failed: {exc}") from exc
                    finally:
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
                assert not thread.is_alive(), "upstream fixture did not stop"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not os.path.isabs(sys.argv[1]):
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    journey(sys.argv[1])
    print("OK: headless health, model metadata, JSON and SSE; two loopback fixture POSTs")

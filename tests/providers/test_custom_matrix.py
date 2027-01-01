#!/usr/bin/env python3
"""Synthetic direct-compatibility matrix: python3 -B tests/providers/test_custom_matrix.py /absolute/path/to/term-llm."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading


PROVIDERS = ("openrouter", "xai", "nearai", "sambanova", "obscurify", "venice", "vllm")
PROMPT = "hello"
CHAT_PATH = "/v1/chat/completions"
TIMEOUT = 10


def model_for(name):
    return f"fixture/{name}-matrix"


def key_for(name):
    return f"fixture-a11-{name}-key"


def reply_for(name):
    return f"Matrix reply from {name}."


MODEL_PROVIDER = {model_for(name): name for name in PROVIDERS}


class RecordedRequest:
    def __init__(self, method, path, headers, raw_body):
        self.method = method
        self.path = path
        self.headers = headers
        self.raw_body = raw_body
        self.json_body = None
        self.json_error = None
        try:
            self.json_body = json.loads(raw_body.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            self.json_error = str(exc)


class QuietServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def sse_reply(name):
    model = model_for(name)
    text = reply_for(name)
    cut = max(1, len(text) // 2)
    chunks = [
        {
            "id": f"chatcmpl-{name}",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": model,
            "choices": [{
                "index": 0,
                "delta": {"role": "assistant", "content": text[:cut]},
                "finish_reason": None,
            }],
        },
        {
            "id": f"chatcmpl-{name}",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": model,
            "choices": [{
                "index": 0,
                "delta": {"content": text[cut:]},
                "finish_reason": None,
            }],
        },
        {
            "id": f"chatcmpl-{name}",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": model,
            "choices": [{
                "index": 0,
                "delta": {},
                "finish_reason": "stop",
            }],
        },
    ]
    payload = "".join(
        "data: " + json.dumps(chunk, separators=(",", ":")) + "\n\n"
        for chunk in chunks
    )
    payload += "data: [DONE]\n\n"
    return payload.encode("utf-8")


@contextmanager
def loopback_server():
    lock = threading.Lock()
    requests = []
    errors = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            return

        def _record(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
                raw_body = self.rfile.read(length) if length > 0 else b""
                headers = {key.lower(): value for key, value in self.headers.items()}
                request = RecordedRequest(self.command, self.path, headers, raw_body)
                with lock:
                    requests.append(request)

                status = 404
                payload = b'{"error":{"message":"unexpected fixture endpoint"}}'
                content_type = "application/json"
                if self.command == "POST" and self.path == CHAT_PATH:
                    model = None
                    if isinstance(request.json_body, dict):
                        model = request.json_body.get("model")
                    name = MODEL_PROVIDER.get(model)
                    if name is None:
                        status = 400
                        payload = b'{"error":{"message":"unexpected fixture model"}}'
                    else:
                        status = 200
                        payload = sse_reply(name)
                        content_type = "text/event-stream"

                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(payload)
            except BaseException as exc:  # noqa: BLE001
                with lock:
                    errors.append(repr(exc))

        do_POST = _record
        do_GET = _record

    server = QuietServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_address[1]}/v1"
    try:
        yield base_url, requests, errors
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def clean_env(root):
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(root / "home"),
        "XDG_CONFIG_HOME": str(root / "config"),
        "XDG_DATA_HOME": str(root / "data"),
        "XDG_STATE_HOME": str(root / "state"),
        "XDG_CACHE_HOME": str(root / "cache"),
        "TMPDIR": str(root / "tmp"),
        "TERM": "xterm-256color",
        "NO_COLOR": "1",
        "LC_ALL": "C.UTF-8",
        "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def check(binary):
    with tempfile.TemporaryDirectory(prefix="a11-matrix-") as tmp, \
            loopback_server() as fixture:
        root = Path(tmp).resolve()
        base_url, requests, errors = fixture
        for part in ("home", "config", "data", "state", "cache", "tmp"):
            (root / part).mkdir()
        env = clean_env(root)

        for name in PROVIDERS:
            model = model_for(name)
            key = key_for(name)
            config = root / f"{name}.yaml"
            config.write_text(
                f"default_provider: {name}\n"
                "providers:\n"
                f"  {name}:\n"
                f"    model: {model}\n"
                f"    api_key: {key}\n"
                f"    base_url: {base_url}\n"
                "sessions:\n"
                "  enabled: false\n",
                encoding="utf-8",
            )
            before = len(requests)
            proc = subprocess.run(
                [
                    str(binary),
                    "--config", str(config),
                    "ask", "--text", "--no-spinner", "--no-session",
                    "-p", f"{name}:{model}",
                    PROMPT,
                ],
                cwd=root,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=TIMEOUT,
                check=False,
            )
            assert proc.returncode == 0, (name, proc.returncode, proc.stdout, proc.stderr)
            reply = reply_for(name)
            assert proc.stdout.strip() == reply, (name, proc.stdout, proc.stderr)
            assert key not in proc.stdout and key not in proc.stderr, (name, proc.stderr)

            new = requests[before:]
            assert len(new) == 1, (name, len(new), proc.stderr)
            request = new[0]
            assert request.method == "POST", (name, request.method)
            assert request.path == CHAT_PATH, (name, request.path)
            assert request.json_error is None and isinstance(request.json_body, dict), (
                name, request.raw_body,
            )
            assert request.headers.get("authorization") == f"Bearer {key}", (
                name, request.headers,
            )
            content_type = request.headers.get("content-type", "")
            assert content_type.split(";")[0].strip().lower() == "application/json", (
                name, request.headers,
            )
            body = request.json_body
            assert body.get("model") == model, (name, body.get("model"))
            assert body.get("stream") is True, (name, body)
            messages = body.get("messages")
            assert isinstance(messages, list), (name, body)
            users = [
                message.get("content")
                for message in messages
                if isinstance(message, dict) and message.get("role") == "user"
            ]
            assert users == [PROMPT], (name, messages)

        assert len(requests) == len(PROVIDERS), (len(requests), requests)
        assert not errors, errors


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(__doc__)
    check(Path(sys.argv[1]).resolve(strict=True))
    print("OK: direct compatibility family streams SSE text through exact loopback endpoints")

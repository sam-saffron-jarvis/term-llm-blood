#!/usr/bin/env python3
"""Isolated SDK adapter loopback regression for a proxy-managed provider.

Run with:
  python3 -B tests/providers/test_custom_sdk.py /absolute/path/to/term-llm

The temporary XDG_CONFIG_HOME/term-llm/config.yaml selects only openrouter
through an explicit loopback proxy. The fixture serves realistic Go proxy
discovery plus the proxied OpenRouter Chat Completions streaming route. Fake
credentials and a local provider base_url keep fallbacks on loopback; no real
config, external host, or inherited provider environment is used.
"""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading


MODEL = "fixture-sdk-model"
CONFIGURED_MODEL = "configured-sdk-model"
PROMPT = "hello over the isolated sdk proxy loopback"
ANSWER_FIRST = "synthetic SDK "
ANSWER_SECOND = "proxy answer"
ANSWER = ANSWER_FIRST + ANSWER_SECOND
PROXY_TOKEN = "synthetic-sdk-proxy-token-0123456789"
SECRETS = (PROXY_TOKEN,)

DISCOVERY_PATH = "/_proxy/client/v2/providers"
ROUTE_PREFIX = "/fixture/openrouter/"
CHAT_PATH = ROUTE_PREFIX + "chat/completions"
BLOCKED_DIRECT_PATH = "/direct-openrouter-blocked"
SDK_SIBLING = "term-llm-provider-sdk"
TIMEOUT = 20


def redact(value):
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    elif not isinstance(value, str):
        value = repr(value)
    for secret in SECRETS:
        value = value.replace(secret, "<redacted>")
    return value


def sse_reply():
    base = {
        "id": "chatcmpl-a11-sdk",
        "object": "chat.completion.chunk",
        "created": 1767000000,
        "model": MODEL,
    }
    events = [
        {**base, "choices": [{"index": 0, "delta": {"role": "assistant"}}]},
        {
            **base,
            "choices": [{
                "index": 0,
                "delta": {"content": ANSWER_FIRST},
            }],
        },
        {
            **base,
            "choices": [{
                "index": 0,
                "delta": {"content": ANSWER_SECOND},
            }],
        },
        {
            **base,
            "choices": [{
                "index": 0,
                "delta": {},
                "finish_reason": "stop",
            }],
        },
        {
            **base,
            "choices": [],
            "usage": {
                "prompt_tokens": 8,
                "completion_tokens": 4,
                "total_tokens": 12,
            },
        },
    ]
    return b"".join(
        b"data: " + json.dumps(event, separators=(",", ":")).encode("utf-8") + b"\n\n"
        for event in events
    ) + b"data: [DONE]\n\n"


class Fixture:
    """Loopback proxy and streamed provider fixture."""

    def __init__(self):
        self.lock = threading.Lock()
        self.requests = []
        self.errors = []
        self.discovery_status = 200
        self.discovery = {
            "revision": 11,
            "providers": [{
                "id": "openrouter",
                "family": "inference",
                "routes": [{
                    "name": "openrouter",
                    "local_prefix": ROUTE_PREFIX,
                    "profile": "openrouter",
                    "websocket": False,
                }],
            }],
        }
        self.httpd = None
        self.thread = None

    @property
    def origin(self):
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def reset(self):
        with self.lock:
            self.requests.clear()
            self.errors.clear()

    def snapshot(self):
        with self.lock:
            return list(self.requests), list(self.errors)

    def start(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):  # noqa: A002
                return

            def _read_body(self):
                length = self.headers.get("Content-Length")
                if length is not None:
                    try:
                        size = int(length)
                    except ValueError:
                        return b""
                    if size <= 0 or size > (1 << 20):
                        return b""
                    return self.rfile.read(size)
                encoding = (self.headers.get("Transfer-Encoding") or "").lower()
                if "chunked" not in encoding:
                    return b""
                pieces = []
                total = 0
                while True:
                    line = self.rfile.readline(65536)
                    if not line:
                        break
                    try:
                        size = int(line.split(b";", 1)[0].strip(), 16)
                    except ValueError:
                        break
                    if size == 0:
                        while True:
                            tail = self.rfile.readline(65536)
                            if tail in (b"", b"\r\n", b"\n"):
                                break
                        break
                    if size < 0 or total + size > (1 << 20):
                        break
                    pieces.append(self.rfile.read(size))
                    total += size
                    self.rfile.read(2)
                return b"".join(pieces)

            def _record(self, raw):
                headers = {key.lower(): value for key, value in self.headers.items()}
                body = None
                if raw:
                    try:
                        body = json.loads(raw.decode("utf-8"))
                    except (UnicodeDecodeError, ValueError):
                        body = None
                record = {
                    "method": self.command,
                    "path": self.path,
                    "headers": headers,
                    "raw_body": raw,
                    "json": body,
                }
                with owner.lock:
                    owner.requests.append(record)
                return record

            def _send(self, status, body, content_type="application/json"):
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if body and self.command != "HEAD":
                        self.wfile.write(body)
                        self.wfile.flush()
                    self.close_connection = True
                except (BrokenPipeError, ConnectionResetError, TimeoutError):
                    pass

            def _safe(self, action):
                try:
                    action()
                except BaseException as exc:  # noqa: BLE001
                    with owner.lock:
                        owner.errors.append(repr(exc))
                    self._send(500, b'{"error":"fixture handler failure"}')

            def do_GET(self):
                self._safe(self._get)

            def _get(self):
                self._record(b"")
                if self.path != DISCOVERY_PATH:
                    self._send(404, b'{"error":"unexpected fixture GET"}')
                    return
                if self.headers.get("Authorization") != "Bearer " + PROXY_TOKEN:
                    self._send(401, b'{"error":"unauthorized"}')
                    return
                if owner.discovery_status != 200:
                    self._send(owner.discovery_status, b'{"error":"synthetic discovery failure"}')
                    return
                payload = json.dumps(owner.discovery, separators=(",", ":")).encode("utf-8")
                self._send(200, payload)

            def do_POST(self):
                self._safe(self._post)

            def _post(self):
                raw = self._read_body()
                record = self._record(raw)
                if self.path != CHAT_PATH:
                    self._send(404, b'{"error":"unexpected fixture POST"}')
                    return
                if self.headers.get("Authorization") != "Bearer " + PROXY_TOKEN:
                    self._send(401, b'{"error":"unauthorized"}')
                    return
                if not isinstance(record["json"], dict):
                    self._send(400, b'{"error":"invalid fixture request body"}')
                    return
                self._send(200, sse_reply(), "text/event-stream")

            def do_CONNECT(self):
                self._safe(self._connect)

            def _connect(self):
                self._record(b"")
                self._send(403, b'{"error":"direct fallback blocked"}')

            def do_PUT(self):
                self._safe(self._reject)

            def do_PATCH(self):
                self._safe(self._reject)

            def do_DELETE(self):
                self._safe(self._reject)

            def do_HEAD(self):
                self._safe(self._reject)

            def _reject(self):
                self._record(self._read_body())
                self._send(405, b'{"error":"method not allowed"}')

        class Server(ThreadingHTTPServer):
            allow_reuse_address = True
            daemon_threads = True

        self.httpd = Server(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(
            target=self.httpd.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )
        self.thread.start()
        return self

    def close(self):
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
        if self.thread is not None:
            self.thread.join(timeout=5)


@contextmanager
def running_fixture():
    fixture = Fixture().start()
    try:
        yield fixture
    finally:
        fixture.close()


def write_config(path, port):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    blocked_direct = f"http://127.0.0.1:{port}{BLOCKED_DIRECT_PATH}"
    text = (
        "default_provider: openrouter\n"
        "providers:\n"
        "  openrouter:\n"
        "    type: openrouter\n"
        f'    model: "{CONFIGURED_MODEL}"\n'
        f'    base_url: "{blocked_direct}"\n'
        "proxy:\n"
        f'  url: "http://127.0.0.1:{port}"\n'
        f'  token: "{PROXY_TOKEN}"\n'
        "  providers: [openrouter]\n"
    )
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)


def make_env(root, origin):
    for name in ("home", "config", "cache", "data", "state", "runtime", "tmp", "work"):
        (root / name).mkdir(mode=0o700, parents=True, exist_ok=True)
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(root / "home"),
        "XDG_CONFIG_HOME": str(root / "config"),
        "XDG_CACHE_HOME": str(root / "cache"),
        "XDG_DATA_HOME": str(root / "data"),
        "XDG_STATE_HOME": str(root / "state"),
        "XDG_RUNTIME_DIR": str(root / "runtime"),
        "TMPDIR": str(root / "tmp"),
        "TERM": "dumb",
        "NO_COLOR": "1",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        "HTTP_PROXY": origin,
        "HTTPS_PROXY": origin,
        "ALL_PROXY": origin,
        "http_proxy": origin,
        "https_proxy": origin,
        "all_proxy": origin,
        "NO_PROXY": "127.0.0.1,localhost,::1",
        "no_proxy": "127.0.0.1,localhost,::1",
    }


def run_ask(binary, config, root, env):
    argv = [
        str(binary),
        "--config", str(config),
        "--no-session",
        "ask", "--text", "--no-spinner",
        "-p", f"openrouter:{MODEL}",
        PROMPT,
    ]
    return subprocess.run(
        argv,
        cwd=str(root / "work"),
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=TIMEOUT,
        check=False,
    )


def check_success(binary, fixture, config, root, env):
    fixture.reset()
    result = run_ask(binary, config, root, env)
    assert result.returncode == 0, redact(
        f"SDK ask failed: rc={result.returncode} stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    assert result.stderr == b"", redact(f"unexpected stderr: {result.stderr!r}")
    assert result.stdout == (ANSWER + "\n").encode("utf-8"), redact(
        f"unexpected stdout: {result.stdout!r}"
    )
    combined = result.stdout + result.stderr
    for secret in SECRETS:
        assert secret.encode("utf-8") not in combined, "fake credential leaked by SDK ask"

    requests, errors = fixture.snapshot()
    assert errors == [], redact(f"fixture handler errors: {errors}")
    summary = [(request["method"], request["path"]) for request in requests]
    assert summary == [("GET", DISCOVERY_PATH), ("POST", CHAT_PATH)], redact(
        f"unexpected fixture requests: {summary!r}"
    )
    discovery, chat = requests

    discovery_headers = discovery["headers"]
    assert discovery_headers.get("authorization") == f"Bearer {PROXY_TOKEN}", (
        "proxy discovery used wrong authorization"
    )
    assert "application/json" in discovery_headers.get("accept", ""), (
        "proxy discovery missing JSON accept"
    )
    capabilities = discovery_headers.get("x-term-llm-proxy-capabilities", "")
    assert "mcp" in capabilities and "stall-guard" in capabilities, (
        "proxy discovery missing Go capability header"
    )

    chat_headers = chat["headers"]
    assert chat_headers.get("authorization") == f"Bearer {PROXY_TOKEN}", (
        "SDK request did not use the proxy token"
    )
    assert chat_headers.get("x-term-llm-proxy-app") == "term-llm", (
        "Go proxy client attribution missing; SDK helper path was not used"
    )
    content_type = chat_headers.get("content-type", "")
    assert content_type.split(";")[0].strip().lower() == "application/json", (
        "SDK chat request missing JSON content type"
    )

    body = chat["json"]
    assert isinstance(body, dict), "SDK chat request body is not a JSON object"
    assert body.get("model") == MODEL, f"wrong model in SDK request: {body.get('model')!r}"
    assert body.get("stream") is True, "SDK chat request was not streaming"
    assert not body.get("tools"), "ask unexpectedly enabled tools"
    messages = body.get("messages")
    assert isinstance(messages, list) and messages, "SDK chat request missing messages"
    users = [
        message.get("content")
        for message in messages
        if isinstance(message, dict) and message.get("role") == "user"
    ]
    assert any(isinstance(text, str) and PROMPT in text for text in users), (
        "prompt missing from SDK chat request"
    )


def check_fail_closed(binary, fixture, config, root, env):
    fixture.reset()
    fixture.discovery_status = 401
    try:
        result = run_ask(binary, config, root, env)
    finally:
        fixture.discovery_status = 200
    assert result.returncode > 0, redact(
        f"failed proxy discovery exited {result.returncode}: {result.stdout!r} {result.stderr!r}"
    )
    assert result.stdout == b"", redact(f"failure wrote stdout: {result.stdout!r}")
    assert result.stderr.strip(), "failure missing diagnostic"
    combined = result.stdout + result.stderr
    for secret in SECRETS:
        assert secret.encode("utf-8") not in combined, "fake credential leaked on proxy failure"

    requests, errors = fixture.snapshot()
    assert errors == [], redact(f"fixture handler errors: {errors}")
    assert requests, "proxy discovery was not attempted"
    summary = [(request["method"], request["path"]) for request in requests]
    assert all(request["method"] == "GET" for request in requests), (
        f"provider request attempted after failed discovery: {summary!r}"
    )
    assert summary[0] == ("GET", DISCOVERY_PATH), f"unexpected first request: {summary!r}"
    assert not any(request["path"] == CHAT_PATH for request in requests), (
        "chat route was called after failed proxy discovery"
    )


def check(binary):
    sdk = binary.resolve().parent / SDK_SIBLING
    assert sdk.is_file(), f"missing staged sibling provider SDK executable: {sdk}"

    with tempfile.TemporaryDirectory(prefix="blood-a11-sdk-") as tmp:
        root = Path(tmp).resolve()
        with running_fixture() as fixture:
            port = fixture.httpd.server_address[1]
            config = root / "config" / "term-llm" / "config.yaml"
            write_config(config, port)
            env = make_env(root, fixture.origin)
            check_success(binary, fixture, config, root, env)
            check_fail_closed(binary, fixture, config, root, env)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    binary = Path(sys.argv[1])
    if not binary.is_file():
        sys.exit(f"binary not found: {binary}")
    check(binary)
    print("OK: proxy-managed openrouter SDK loopback discovery, streamed ask, and fail-closed fallback")

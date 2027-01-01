#!/usr/bin/env python3
"""Local compatible-provider failure fixture for the Blood a11 port.

Run with:
  python3 -B tests/providers/test_custom_failures.py /absolute/path/to/term-llm

An ephemeral 127.0.0.1 OpenAI-compatible server serves 401, 429, 500,
malformed success bodies and redirects. Every failure must exit cleanly
without stdout, expose no fake API token or response-body canary, make no
retry/repeat request, and never follow a redirect. All names, keys and
addresses are synthetic; no real configuration or external host is used.
"""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading


PROVIDER = "fixturecompat"
MODEL = "fixturemodel"
TOKEN = "fake-a11-key-not-real-91c7"
PROMPT = "hello"
CONTROL_REPLY = "A11 synthetic control reply."
CHAT_PATH = "/v1/chat/completions"
TIMEOUT = 15


def success_response():
    chunks = [
        {
            "id": "chatcmpl-a11-fake",
            "object": "chat.completion.chunk",
            "model": MODEL,
            "choices": [{
                "index": 0,
                "delta": {"role": "assistant", "content": CONTROL_REPLY},
                "finish_reason": None,
            }],
        },
        {
            "id": "chatcmpl-a11-fake",
            "object": "chat.completion.chunk",
            "model": MODEL,
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        },
    ]
    body = b"".join(
        b"data: " + json.dumps(chunk).encode("utf-8") + b"\n\n"
        for chunk in chunks
    ) + b"data: [DONE]\n\n"
    return 200, {"Content-Type": "text/event-stream"}, body


class FailureServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, handler):
        super().__init__(("127.0.0.1", 0), handler)
        self.lock = threading.Lock()
        self.requests = []
        self.errors = []
        self.case = success_response()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _read_body(self):
        length = self.headers.get("Content-Length")
        if length:
            size = int(length)
            return self.rfile.read(size) if size > 0 else b""
        encoding = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in encoding:
            pieces = []
            while True:
                line = self.rfile.readline()
                if not line:
                    break
                size = int(line.split(b";", 1)[0].strip(), 16)
                if size == 0:
                    self.rfile.readline()
                    break
                pieces.append(self.rfile.read(size))
                self.rfile.read(2)
            return b"".join(pieces)
        return b""

    def _handle(self):
        server = self.server
        try:
            record = {
                "method": self.command,
                "path": self.path,
                "headers": {key.lower(): value for key, value in self.headers.items()},
                "body": self._read_body(),
            }
            with server.lock:
                index = len(server.requests)
                server.requests.append(record)
                case = server.case
            # A failed first request is answered exactly once as configured.
            # Any unexpected extra request gets a success frame so a retry loop
            # terminates quickly and the exact request count fails the test.
            status, headers, body = case if index == 0 else success_response()
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD" and body:
                self.wfile.write(body)
            self.close_connection = True
        except BaseException as exc:  # noqa: BLE001
            with server.lock:
                server.errors.append(repr(exc))
            try:
                self.send_error(500)
            except Exception:
                pass

    do_GET = _handle
    do_POST = _handle
    do_PUT = _handle
    do_PATCH = _handle
    do_DELETE = _handle
    do_HEAD = _handle


@contextmanager
def running_server():
    server = FailureServer(Handler)
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.02},
        daemon=True,
    )
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def reset(*servers):
    for server in servers:
        with server.lock:
            server.requests.clear()
            server.errors.clear()


def build_cases(trap):
    target = f"http://127.0.0.1:{trap.server_port}{CHAT_PATH}"

    def json_bytes(value):
        return json.dumps(value).encode("utf-8")

    cases = []

    canary = "FFAKEBODY401CANARY9f2c"
    cases.append({
        "name": "401 unauthorized",
        "status": 401,
        "headers": {"Content-Type": "application/json"},
        "body": json_bytes({
            "error": {
                "message": f"fake rejected credential {TOKEN} {canary}",
                "type": "authentication_error",
            }
        }),
        "canaries": (canary,),
    })

    canary = "FFAKEBODY429CANARY4a7e"
    cases.append({
        "name": "429 rate limited",
        "status": 429,
        "headers": {"Content-Type": "application/json", "Retry-After": "0"},
        "body": json_bytes({
            "error": {
                "message": f"fake rate limit {canary}",
                "type": "rate_limit_error",
            }
        }),
        "canaries": (canary,),
    })

    canary = "FFAKEBODY500CANARY7b13"
    cases.append({
        "name": "500 server error",
        "status": 500,
        "headers": {"Content-Type": "application/json"},
        "body": json_bytes({
            "id": "chatcmpl-a11-fake-500",
            "object": "chat.completion",
            "model": MODEL,
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": canary},
                "finish_reason": "stop",
            }],
        }),
        "canaries": (canary,),
    })

    canary = "FFAKEBODYBADJSONCANARY3c8d"
    cases.append({
        "name": "malformed JSON body",
        "status": 200,
        "headers": {"Content-Type": "application/json"},
        "body": (
            '{"choices":[{"index":0,"message":{"role":"assistant","content":"'
            + canary
        ).encode("utf-8"),
        "canaries": (canary,),
    })

    canary = "FFAKEBODYBADSSECANARY5e6a"
    cases.append({
        "name": "malformed SSE event",
        "status": 200,
        "headers": {"Content-Type": "text/event-stream"},
        "body": (
            b'data: {"choices":[{"index":0,"delta":{"content":"'
            + canary.encode("utf-8")
            + b'"}}\n\n'
            + b"data: [DONE]\n\n"
        ),
        "canaries": (canary,),
    })

    for status in (302, 307):
        canary = f"FFAKEBODYREDIRECT{status}CANARY8d1b"
        cases.append({
            "name": f"{status} redirect",
            "status": status,
            "headers": {
                "Content-Type": "text/plain; charset=utf-8",
                "Location": target,
            },
            "body": canary.encode("utf-8"),
            "canaries": (canary,),
        })

    return cases


def ask_argv(binary, config):
    return [
        str(binary),
        "--config", str(config),
        "--no-session",
        "ask", "--text", "--no-spinner",
        "-p", f"{PROVIDER}:{MODEL}",
        PROMPT,
    ]


def run_ask(binary, config, env, cwd):
    return subprocess.run(
        ask_argv(binary, config),
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=TIMEOUT,
    )


def check_request(label, request):
    assert request["method"] == "POST", (label, request)
    assert request["path"] == CHAT_PATH, (label, request)
    assert request["headers"].get("authorization") == f"Bearer {TOKEN}", (
        label,
        "missing or wrong fake bearer credential",
        request["headers"],
    )


def check_control(binary, config, env, cwd, primary, trap):
    reset(primary, trap)
    primary.case = success_response()
    result = run_ask(binary, config, env, cwd)
    assert result.returncode == 0, (
        "control ask failed", result.returncode, result.stdout, result.stderr,
    )
    assert CONTROL_REPLY.encode("utf-8") in result.stdout, result.stdout
    assert result.stderr == b"", ("control ask wrote stderr", result.stderr)
    combined = result.stdout + result.stderr
    assert TOKEN.encode("utf-8") not in combined, "fake token leaked on success"
    assert len(primary.requests) == 1, ("control request count", primary.requests)
    check_request("control", primary.requests[0])
    payload = json.loads(primary.requests[0]["body"].decode("utf-8"))
    assert payload.get("model") == MODEL, payload
    messages = payload.get("messages") or []
    assert any(
        isinstance(message, dict)
        and message.get("role") == "user"
        and isinstance(message.get("content"), str)
        and PROMPT in message["content"]
        for message in messages
    ), messages
    assert trap.requests == [], ("control contacted redirect target", trap.requests)
    assert not primary.errors and not trap.errors, (primary.errors, trap.errors)


def check_failure(case, result, primary, trap):
    label = case["name"]
    assert len(primary.requests) == 1, (
        label, "failure retried or repeated the provider request", primary.requests,
    )
    assert trap.requests == [], (
        label, "redirect was followed", trap.requests,
    )
    assert result.returncode > 0, (
        label, "expected positive CLI error exit", result.returncode,
        result.stdout[:400], result.stderr[-400:],
    )
    assert result.stdout == b"", (label, "failure wrote stdout", result.stdout[:400])
    assert result.stderr.strip(), (label, "missing error diagnostic")
    combined = result.stdout + result.stderr
    for secret in (TOKEN, *case["canaries"]):
        assert secret.encode("utf-8") not in combined, (
            label, "leaked secret or response body", secret, combined[-600:],
        )
    check_request(label, primary.requests[0])
    assert not primary.errors and not trap.errors, (
        label, "fixture handler errors", primary.errors, trap.errors,
    )


def check(binary, root):
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(root / "home"),
        "XDG_CONFIG_HOME": str(root / "config"),
        "XDG_CACHE_HOME": str(root / "cache"),
        "XDG_DATA_HOME": str(root / "data"),
        "XDG_STATE_HOME": str(root / "state"),
        "TMPDIR": str(root / "tmp"),
        "TERM": "dumb",
        "NO_COLOR": "1",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TERM_LLM_SKIP_UPDATE_CHECK": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    for name in ("home", "config", "cache", "data", "state", "tmp", "work"):
        (root / name).mkdir(parents=True, exist_ok=True)
    cwd = root / "work"

    with running_server() as primary, running_server() as trap:
        config = root / "config.yaml"
        config.write_text(
            f"default_provider: {PROVIDER}\n"
            "providers:\n"
            f"  {PROVIDER}:\n"
            "    type: openai_compatible\n"
            f'    base_url: "http://127.0.0.1:{primary.server_port}/v1"\n'
            f"    model: {MODEL}\n"
            f'    api_key: "{TOKEN}"\n',
            encoding="utf-8",
        )
        config.chmod(0o600)

        check_control(binary, config, env, cwd, primary, trap)

        for case in build_cases(trap):
            reset(primary, trap)
            primary.case = (
                case["status"], case["headers"], case["body"],
            )
            result = run_ask(binary, config, env, cwd)
            check_failure(case, result, primary, trap)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"Usage: {sys.argv[0]} /absolute/path/to/term-llm")
    binary = Path(sys.argv[1])
    if not binary.is_file():
        sys.exit(f"binary not found: {binary}")
    with tempfile.TemporaryDirectory(prefix="blood-a11-failures-") as temp:
        check(binary, Path(temp).resolve())
    print(
        "OK: compatible endpoint 401/429/500/malformed/redirect fail without "
        "leaks, repeats or follows"
    )

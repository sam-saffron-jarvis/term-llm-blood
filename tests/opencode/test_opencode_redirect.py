#!/usr/bin/env python3
"""Direct opencode-go redirects must not be forwarded or replayed.

Run with: python3 -B tests/opencode/test_opencode_redirect.py /absolute/path/to/term-llm
"""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading

from opencode_fixture import OC


MODEL = "deepseek-v4.1-flash-max"
PROMPT = "hello"
CHAT_PATH = "/v1/chat/completions"


def sse_reply(text="unexpected request"):
    chunks = [
        {
            "choices": [{
                "index": 0,
                "delta": {"content": text},
                "finish_reason": None,
            }],
        },
        {
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        },
    ]
    body = b"".join(
        b"data: " + json.dumps(chunk).encode("utf-8") + b"\n\n"
        for chunk in chunks
    ) + b"data: [DONE]\n\n"
    return "text/event-stream", body


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, respond):
        super().__init__(("127.0.0.1", 0), Handler)
        self.lock = threading.Lock()
        self.requests = []
        self.errors = []
        self.respond = respond


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _body(self):
        length = self.headers.get("Content-Length")
        if not length:
            return b""
        size = int(length)
        return self.rfile.read(size) if size > 0 else b""

    def _handle(self):
        try:
            body = self._body()
            with self.server.lock:
                index = len(self.server.requests)
                self.server.requests.append({
                    "method": self.command,
                    "path": self.path,
                    "headers": {
                        key.lower(): value for key, value in self.headers.items()
                    },
                    "body": body,
                })
            status, content_type, payload, extra = self.server.respond(index)
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            for name, value in extra.items():
                self.send_header(name, value)
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD" and payload:
                self.wfile.write(payload)
            self.close_connection = True
        except BaseException as exc:  # noqa: BLE001
            with self.server.lock:
                self.server.errors.append(repr(exc))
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
    do_OPTIONS = _handle


@contextmanager
def running_server(respond):
    server = Server(respond)
    thread = threading.Thread(
        target=server.serve_forever,
        kwargs={"poll_interval": 0.01},
        daemon=True,
    )
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def check_status(binary, status):
    marker = f"a12-private-redirect-body-{status}"
    with OC(binary) as f:
        def trap_respond(_index):
            content_type, payload = sse_reply("redirect followed")
            return 200, content_type, payload, {}

        with running_server(trap_respond) as trap:
            location = (
                f"http://127.0.0.1:{trap.server_address[1]}/redirect-target"
            )
            payload = f"{marker} {f.token}".encode("utf-8")

            def primary_respond(index):
                if index == 0:
                    return (
                        status,
                        "text/plain; charset=utf-8",
                        payload,
                        {"Location": location},
                    )
                # Answer any retry so a broken loop ends quickly and the
                # single-request assertion reports it.
                content_type, body = sse_reply()
                return 200, content_type, body, {}

            with running_server(primary_respond) as primary:
                f.config.write_text(
                    "default_provider: opencode-go\n"
                    "providers:\n"
                    "  opencode-go:\n"
                    "    type: opencode-go\n"
                    f"    model: {MODEL}\n"
                    f'    base_url: "http://127.0.0.1:{primary.server_address[1]}/v1"\n'
                    f'    api_key: "{f.token}"\n'
                    "sessions:\n"
                    "  enabled: false\n",
                    encoding="utf-8",
                )

                result = f.run(
                    "ask", "--text", "--no-spinner", "-p",
                    f"opencode-go:{MODEL}", PROMPT,
                )

                assert result.returncode > 0, (
                    status, result.returncode, result.stdout, result.stderr,
                )
                combined = result.stdout + result.stderr
                assert f.token not in combined, (
                    status, "fake token leaked", combined,
                )
                assert marker not in combined, (
                    status, "redirect body leaked", combined,
                )

                requests = [
                    (request["method"], request["path"])
                    for request in primary.requests
                ]
                assert requests == [("POST", CHAT_PATH)], (status, requests)
                assert (
                    primary.requests[0]["headers"].get("authorization")
                    == f"Bearer {f.token}"
                ), (status, primary.requests[0]["headers"])
                assert trap.requests == [], (
                    status, "redirect location was forwarded", trap.requests,
                )
                assert f.requests == [], (
                    status, "direct request contacted the proxy fixture",
                    f.requests,
                )
                assert not primary.errors and not trap.errors, (
                    primary.errors, trap.errors,
                )


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")

    for status in (302, 307):
        check_status(sys.argv[1], status)

    print("OK: Direct opencode-go 302/307 redirects are not followed or replayed")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Check OpenRouter credential custody without a provider SDK sibling.

Run: python3 -B tests/providers/test_delegated_scope.py /absolute/path/to/term-llm
"""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


NAME = "openrouter"
MODEL = "fixture/scope-chat"
PROMPT = "hello from the isolated A33 scope test"
DISCOVERY = "/_proxy/client/v2/providers"
MOUNT = "/fixture/openrouter/"
ORIGIN_CHAT = "/synthetic-api/v1/chat/completions"
PROXY_CHAT = MOUNT + "chat/completions"
TOKEN = "synthetic-fixture-token-1234"
ORIGIN_KEY = "synthetic-a33-origin-key"
ORIGIN_HEADER = "x-fixture-origin"
ORIGIN_VALUE = "synthetic-a33-origin-header"
AMBIENT_KEY = "synthetic-a33-unused-env-key"
DISCOVERY_DOC = {
    "revision": 1,
    "providers": [{
        "id": NAME,
        "family": "inference",
        "routes": [{"name": NAME, "profile": NAME, "local_prefix": MOUNT,
                    "websocket": False}],
    }],
}


def answer(text):
    chunks = []
    for delta, finish in (({"role": "assistant", "content": text}, None), ({}, "stop")):
        chunks.append({
            "id": "chatcmpl-a33-scope", "object": "chat.completion.chunk", "model": MODEL,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        })
    return ("".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks)
            + "data: [DONE]\n\n").encode()


@contextmanager
def endpoint(chat_path, text, proxy=False):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def record(self, body=b""):
            requests.append((self.command, self.path, self.headers, body))

        def send(self, status, content_type, body):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            self.record()
            if proxy and self.path == DISCOVERY:
                self.send(200, "application/json", json.dumps(DISCOVERY_DOC).encode())
            else:
                self.send(404, "application/json", b"{}")

        def do_POST(self):
            size = int(self.headers.get("Content-Length", "0"))
            self.record(self.rfile.read(size))
            if self.path == chat_path:
                self.send(200, "text/event-stream", answer(text))
            else:
                self.send(404, "application/json", b"{}")

        def do_CONNECT(self):
            self.record()
            self.send(403, "application/json", b"{}")

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            thread.join()


def check(binary, temp, mode):
    with endpoint(ORIGIN_CHAT, "synthetic origin reply") as (origin, origin_requests), \
            endpoint(PROXY_CHAT, "synthetic proxy reply", proxy=True) as (proxy, proxy_requests):
        config = temp / "config.yaml"
        settings = (
            f"default_provider: {NAME}\nproviders:\n  {NAME}:\n"
            f"    model: {MODEL}\n    base_url: {origin}/synthetic-api/v1\n"
            f"    api_key: {ORIGIN_KEY}\n    headers:\n      {ORIGIN_HEADER}: {ORIGIN_VALUE}\n"
        )
        if mode != "standalone":
            settings += f"proxy:\n  url: {proxy}\n  token: {TOKEN}\n  {mode}: [{NAME}]\n"
        config.write_text(settings, encoding="utf-8")
        config.chmod(0o600)
        env = {
            "TERM": "dumb", "NO_COLOR": "1", "LANG": "C.UTF-8",
            "TERM_LLM_SKIP_UPDATE_CHECK": "1", "OPENROUTER_API_KEY": AMBIENT_KEY,
            # Reject unexpected external HTTP(S) fallbacks at the loopback fixture.
            "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1",
        }
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[key] = env[key.lower()] = proxy
        for key in ("HOME", "PATH", "TMPDIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
                    "XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR"):
            directory = temp / key
            directory.mkdir(mode=0o700, exist_ok=True)
            env[key] = str(directory)

        result = subprocess.run(
            [str(binary), "--config", str(config), "--no-session", "ask", "--text",
             "--no-spinner", "--tools", "none", "-p", f"{NAME}:{MODEL}", PROMPT],
            cwd=temp, env=env, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, timeout=20, check=False,
        )
        assert result.returncode == 0, f"{mode}: CLI exited {result.returncode}"
        assert not result.stderr, f"{mode}: unexpected diagnostics"

        delegated = mode == "providers"
        target = "proxy" if delegated else "origin"
        assert result.stdout.strip() == f"synthetic {target} reply", f"{mode}: wrong reply"
        expected_origin = [] if delegated else [("POST", ORIGIN_CHAT)]
        expected_proxy = [("GET", DISCOVERY), ("POST", PROXY_CHAT)] if delegated else []
        assert [r[:2] for r in origin_requests] == expected_origin, f"{mode}: wrong origin traffic"
        assert [r[:2] for r in proxy_requests] == expected_proxy, f"{mode}: wrong proxy traffic"

        for _, _, headers, body in proxy_requests:
            assert headers.get_all("Authorization") == [f"Bearer {TOKEN}"], "wrong proxy auth"
            assert ORIGIN_HEADER not in headers, "origin-only header reached proxy"
            for value in (ORIGIN_KEY, ORIGIN_VALUE, AMBIENT_KEY):
                assert value not in str(headers) and value.encode() not in body, "local data reached proxy"
        for _, _, headers, body in origin_requests:
            assert headers.get_all("Authorization") == [f"Bearer {ORIGIN_KEY}"], "wrong origin auth"
            assert headers.get_all(ORIGIN_HEADER) == [ORIGIN_VALUE], "missing direct header"
            for value in (TOKEN, AMBIENT_KEY):
                assert value not in str(headers) and value.encode() not in body, "non-origin key reached origin"
        chat = json.loads((proxy_requests if delegated else origin_requests)[-1][3])
        assert chat.get("model") == MODEL and chat.get("stream") is True, f"{mode}: invalid chat body"
        assert PROMPT in json.dumps(chat.get("messages")), f"{mode}: missing prompt"


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    with tempfile.TemporaryDirectory(prefix="a33-scope-") as directory:
        temp = Path(directory)
        binary = temp / "term-llm"
        shutil.copy2(sys.argv[1], binary)
        for mode in ("standalone", "direct", "providers"):
            check(binary, temp, mode)
    print("OK: OpenRouter standalone, proxy.direct and proxy.providers preserve credential custody")


if __name__ == "__main__":
    main()

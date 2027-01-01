"""Run with python3 -B tests/providers/test_delegated_headerscheck.py /absolute/path/to/term-llm."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread


TOKEN = "synthetic-fixture-token-1234"
LOCAL_KEY = "synthetic-openrouter-direct-key"
ENV_KEY = "synthetic-openrouter-env-key"
LOCAL_HEADER = "synthetic-openrouter-direct-header"
MODEL = "fixture/chat"
DISCOVERY = "/_proxy/client/v2/providers"
MOUNT = "/fixture/openrouter/"
CHAT = MOUNT + "chat/completions"
ATTRIBUTION = {
    "X-Term-LLM-Proxy-App": "term-llm",
    "HTTP-Referer": "https://github.com/term-llm/term-llm",
    "X-Title": "term-llm",
}


def check(binary):
    requests = []
    discovery = {"revision": 1, "providers": [{
        "id": "openrouter", "family": "inference", "routes": [{
            "name": "fixture-openrouter-alias", "profile": "openrouter",
            "local_prefix": MOUNT, "websocket": False,
        }],
    }]}
    reply = "Delegated OpenRouter attribution verified."
    chunks = [
        {"index": 0, "delta": {"role": "assistant", "content": reply}, "finish_reason": None},
        {"index": 0, "delta": {}, "finish_reason": "stop"},
    ]
    stream = b"".join(b"data: " + json.dumps({
        "id": "fixture-chat", "object": "chat.completion.chunk", "model": MODEL,
        "choices": [chunk],
    }).encode() + b"\n\n" for chunk in chunks) + b"data: [DONE]\n\n"

    class Peer(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(3)
            super().setup()

        def log_message(self, *_):
            pass

        def serve(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if 0 <= length <= 65536 else b""
            requests.append((self.command, self.path, self.headers, raw))
            status, kind, body = 404, "application/json", b"{}"
            if self.headers.get_all("Authorization") == [f"Bearer {TOKEN}"]:
                if (self.command, self.path) == ("GET", DISCOVERY):
                    status, body = 200, json.dumps(discovery).encode()
                elif (self.command, self.path) == ("POST", CHAT):
                    status, kind, body = 200, "text/event-stream", stream
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = serve

    with TemporaryDirectory(prefix="a33-headerscheck-") as tmp, HTTPServer(("127.0.0.1", 0), Peer) as peer:
        root = Path(tmp)
        home = root / "home"
        home.mkdir()
        empty_path = root / "bin"
        empty_path.mkdir()
        exe = root / "term-llm"
        shutil.copy2(binary, exe)
        config = root / "config.yaml"
        base = f"http://127.0.0.1:{peer.server_port}"
        config.write_text(f"""default_provider: openrouter
providers:
  openrouter:
    model: {MODEL}
    api_key: {LOCAL_KEY}
    base_url: {base}/direct-only/v1
    headers:
      X-Fixture-Direct: {LOCAL_HEADER}
      hTtP-rEfErEr: {base}/direct-only
      x-TiTlE: {LOCAL_HEADER}
      X-OpenRouter-Title: {LOCAL_HEADER}
proxy:
  url: {base}
  token: {TOKEN}
  providers: [openrouter]
""", encoding="utf-8")
        config.chmod(0o600)
        env = {
            "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"),
            "PATH": str(empty_path), "LC_ALL": "C.UTF-8", "TERM_LLM_SKIP_UPDATE_CHECK": "1",
            "OPENROUTER_API_KEY": ENV_KEY,
        }
        thread = Thread(target=peer.serve_forever, args=(0.02,))
        thread.start()
        try:
            result = subprocess.run(
                [str(exe), "--config", str(config), "ask", "--text", "--no-spinner",
                 "--no-session", "--no-search", "--tools", "none", "-p", f"openrouter:{MODEL}",
                 "Hello over the delegated OpenRouter route."],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
            )
        finally:
            peer.shutdown()
            thread.join()

    for marker in (TOKEN, LOCAL_KEY, ENV_KEY, LOCAL_HEADER):
        assert marker.encode() not in result.stdout + result.stderr, "fixture value leaked to output"
    assert [(method, path) for method, path, _, _ in requests] == [
        ("GET", DISCOVERY), ("POST", CHAT),
    ], "expected exactly discovery and delegated chat, without a direct request"
    assert result.returncode == 0, f"ask returned {result.returncode}"
    assert result.stdout.strip() == reply.encode(), "unexpected streamed answer"
    for method, _, headers, raw in requests:
        assert headers.get_all("Authorization") == [f"Bearer {TOKEN}"], "incorrect scoped auth"
        for name in ("X-Fixture-Direct", "X-OpenRouter-Title", "X-Api-Key", "Api-Key", "Proxy-Authorization"):
            assert name not in headers, f"unexpected header {name}"
        for marker in (LOCAL_KEY, ENV_KEY, LOCAL_HEADER, "/direct-only"):
            assert all(marker not in value for value in headers.values()), "local config reached proxy headers"
            assert marker.encode() not in raw, "local config reached proxy body"
        for name, expected in ATTRIBUTION.items():
            assert headers.get_all(name) == ([expected] if method == "POST" else None), (
                f"missing, duplicate or incorrect {name} on {method}"
            )
    payload = json.loads(requests[-1][3])
    assert payload.get("model") == MODEL and payload.get("stream") is True, "incorrect chat payload"
    print("OK: OpenRouter discovery alias, credential isolation, and canonical attribution")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]))

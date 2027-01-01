"""Run: python3 -B tests/providers/test_delegated_catalog_tagheaders.py /absolute/path/to/term-llm."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread


TOKEN = "sk-tlp-" + "0123456789abcdef" * 4
TAG = "Fixture.Host_A-2"
TAGGED = f"{TOKEN}.{TAG}"
DIRECT_KEY = "synthetic-direct-key-not-for-proxy"
DISCOVERY = "/_proxy/client/v2/providers"
ANSWER = "Tagged delegated ask succeeded."
AUTH_HEADERS = ("Authorization", "Proxy-Authorization", "X-Api-Key", "Api-Key",
                "X-Goog-Api-Key", "X-Goog-User-Project", "Xi-Api-Key", "X-Key",
                "X-Subscription-Token")


def stream_for(provider, model):
    if provider == "gemini":
        event = {"candidates": [{"index": 0, "finishReason": "STOP", "content": {
            "role": "model", "parts": [{"text": ANSWER}],
        }}]}
        return f"data: {json.dumps(event)}\n\n".encode()

    events = [
        {"type": "message_start", "message": {
            "id": "msg_fixture", "type": "message", "role": "assistant", "model": model,
            "content": [], "usage": {"input_tokens": 3, "output_tokens": 1},
        }},
        {"type": "content_block_start", "index": 0,
         "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0,
         "delta": {"type": "text_delta", "text": ANSWER}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
         "usage": {"output_tokens": 4}},
        {"type": "message_stop"},
    ]
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


def check(source, provider, model, auth_header, operation):
    mount = f"/tag-fixture/{provider}/"
    discovery = {"revision": 1, "providers": [{
        "id": provider, "family": "inference", "config": {"allowed_models": [model]},
        "routes": [{"name": provider, "profile": provider, "local_prefix": mount,
                    "websocket": False}],
    }]}
    expected = [("GET", DISCOVERY), ("POST", mount + operation)]
    trace = []
    failures = []

    class Peer(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(3)
            super().setup()

        def log_message(self, *_):
            pass

        def reply(self, status, data, mime="application/json"):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def serve(self):
            request = (self.command, self.path)
            trace.append(request)
            if request not in expected:
                return self.reply(404, b"{}")

            is_discovery = request == expected[0]
            header = "Authorization" if is_discovery else auth_header
            value = f"Bearer {TAGGED}" if is_discovery else TAGGED
            auth_ok = self.headers.get_all(header) == [value] and all(
                name not in self.headers for name in AUTH_HEADERS if name != header)
            version = ["2023-06-01"] if not is_discovery and provider == "anthropic" else None
            extras_ok = (self.headers.get_all("Anthropic-Version") == version and
                         "X-Fixture-Direct" not in self.headers and
                         all(DIRECT_KEY not in v and TOKEN not in v
                             for k, v in self.headers.items() if k.lower() != header.lower()))
            if not auth_ok or not extras_ok:
                failures.append("incorrect, duplicate, or unexpected credential/protocol headers")
                return self.reply(401, b"{}")

            if is_discovery:
                return self.reply(200, json.dumps(discovery).encode())
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 65_536:
                failures.append("invalid request length")
                return self.reply(400, b"{}")
            body = self.rfile.read(length)
            if any(marker.encode() in body for marker in (TOKEN, DIRECT_KEY)):
                failures.append("credential reached request body")
                return self.reply(400, b"{}")
            self.reply(200, stream_for(provider, model), "text/event-stream")

        do_GET = do_POST = serve

    with TemporaryDirectory(prefix="a34-tagheaders-") as directory, \
            HTTPServer(("127.0.0.1", 0), Peer) as peer:
        root = Path(directory)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        exe = bin_dir / "term-llm"
        shutil.copy2(source, exe)
        config = root / "config.yaml"
        base = f"http://127.0.0.1:{peer.server_port}"
        config.write_text(f"""default_provider: {provider}
providers:
  {provider}:
    type: {provider}
    model: {model}
    allowed_models: [{model}]
    base_url: {base}/unexpected-direct
    api_key: {DIRECT_KEY}
    headers:
      X-Fixture-Direct: direct-only
proxy:
  url: {base}
  token: {TOKEN}
  tag: {TAG}
  providers: [{provider}]
""", encoding="utf-8")
        config.chmod(0o600)
        env = {"HOME": str(root), "PATH": str(bin_dir), "TMPDIR": str(root),
               "XDG_CONFIG_HOME": str(root / "config"), "XDG_DATA_HOME": str(root / "data"),
               "XDG_CACHE_HOME": str(root / "cache"), "XDG_STATE_HOME": str(root / "state"),
               "LC_ALL": "C.UTF-8", "TERM": "dumb", "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
        worker = Thread(target=peer.serve_forever, args=(0.02,))
        worker.start()
        try:
            result = subprocess.run(
                [exe, "--config", config, "ask", "--no-session", "--text", "--no-spinner",
                 "--no-search", "--tools", "none", "-p", f"{provider}:{model}", "Fixture prompt."],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
            )
        finally:
            peer.shutdown()
            worker.join()

    assert all(marker.encode() not in result.stdout + result.stderr
               for marker in (TOKEN, DIRECT_KEY)), f"{provider}: credential echoed to CLI"
    assert not failures, f"{provider}: {', '.join(failures)}"
    assert trace == expected, f"{provider}: expected discovery and native POST only"
    assert result.returncode == 0, f"{provider}: ask exited {result.returncode}"
    assert result.stdout.strip() == ANSWER.encode(), f"{provider}: unexpected streamed answer"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    binary = Path(sys.argv[1])
    check(binary, "anthropic", "claude-sonnet-4-6", "X-Api-Key", "v1/messages")
    check(binary, "gemini", "gemini-2.5-flash", "X-Goog-Api-Key",
          "models/gemini-2.5-flash:streamGenerateContent?alt=sse")
    print("OK: tagged Anthropic and Gemini SDK-free ask authentication")

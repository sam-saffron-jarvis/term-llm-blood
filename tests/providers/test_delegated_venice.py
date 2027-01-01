"""SDK-free delegated Venice ask: python3 -B tests/providers/test_delegated_venice.py /abs/path/to/term-llm."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading


NAME = "venice"
MODEL = "venice-uncensored"
TOKEN = "synthetic-fixture-token-1234"
PROMPT = "Echo this fixture prompt: café."
DISCOVERY = "/_proxy/client/v2/providers"
MOUNT = "/fixture/venice/"
CHAT = MOUNT + "chat/completions"
ANSWER = ("Delegated Venice", " says café.")


def stream_reply():
    choices = [({"content": part}, None) for part in ANSWER] + [({}, "stop")]
    return ("".join(
        "data: " + json.dumps({
            "id": "chatcmpl-venice-fixture",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": MODEL,
            "choices": [{"index": 0, "delta": delta, "finish_reason": reason}],
        }) + "\n\n"
        for delta, reason in choices
    ) + "data: [DONE]\n\n").encode()


@contextmanager
def peer(delegated):
    requests = []
    payloads = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, status, kind, body):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def authorized(self):
            requests.append((self.command, self.path))
            return (
                delegated
                and self.headers.get_all("Authorization") == [f"Bearer {TOKEN}"]
                and all(header not in self.headers for header in (
                    "x-api-key", "api-key", "x-goog-api-key",
                ))
            )

        def do_GET(self):
            if not self.authorized() or self.path != DISCOVERY:
                self.reply(400, "application/json", b"{}")
                return
            discovery = {"revision": 1, "providers": [{
                "id": NAME, "family": "inference", "routes": [{
                    "name": NAME, "profile": NAME, "local_prefix": MOUNT,
                    "websocket": False,
                }],
            }]}
            self.reply(200, "application/json", json.dumps(discovery).encode())

        def do_POST(self):
            if (not self.authorized() or self.path != CHAT
                    or self.headers.get_content_type() != "application/json"):
                self.reply(400, "application/json", b"{}")
                return
            try:
                length = int(self.headers["Content-Length"])
                if not 0 < length <= 65536:
                    raise ValueError("invalid content length")
                payloads.append(json.loads(self.rfile.read(length)))
            except (TypeError, ValueError, OSError):
                self.reply(400, "application/json", b"{}")
                return
            self.reply(200, "text/event-stream", stream_reply())

    class Server(ThreadingHTTPServer):
        daemon_threads = False

        def get_request(self):
            conn, addr = super().get_request()
            conn.settimeout(3)
            return conn, addr

    with Server(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, args=(0.02,))
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests, payloads
        finally:
            server.shutdown()
            worker.join()


def main(binary):
    with TemporaryDirectory(prefix="a33-venice-") as tmp, peer(True) as proxy, peer(False) as direct:
        root = Path(tmp)
        home = root / "home"
        home.mkdir()
        isolated_path = root / "bin"
        isolated_path.mkdir()
        exe = isolated_path / "term-llm"
        shutil.copy2(binary, exe)
        config = root / "config.yaml"
        config.write_text(f"""default_provider: {NAME}
providers:
  {NAME}:
    model: {MODEL}
    base_url: {direct[0]}/local-only
proxy:
  url: {proxy[0]}
  token: {TOKEN}
  providers: [{NAME}]
""", encoding="utf-8")
        result = subprocess.run(
            [str(exe), "--config", str(config), "ask", "--text", "--no-spinner",
             "--no-session", "--no-search", "--tools", "none", "-p", f"{NAME}:{MODEL}", PROMPT],
            cwd=root, stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
            env={"HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"),
                 "PATH": str(isolated_path), "LC_ALL": "C.UTF-8",
                 "TERM_LLM_SKIP_UPDATE_CHECK": "1"},
        )

    assert TOKEN.encode() not in result.stdout + result.stderr, "proxy token leaked"
    assert not direct[1], "delegated ask sent traffic to the provider's local base_url"
    assert proxy[1] == [("GET", DISCOVERY), ("POST", CHAT)], "unexpected proxy request sequence"
    assert result.returncode == 0, f"ask exited with {result.returncode}"
    assert result.stdout == ("".join(ANSWER) + "\n").encode(), "unexpected streamed text"
    body, = proxy[2]
    assert body.get("model") == MODEL and body.get("stream") is True
    assert [PROMPT] == [
        message.get("content") for message in body["messages"] if message.get("role") == "user"
    ]
    print("OK: SDK-free Venice ask used authenticated discovery and the delegated stream")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())

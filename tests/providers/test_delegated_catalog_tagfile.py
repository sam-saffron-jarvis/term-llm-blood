#!/usr/bin/env python3
"""Verify a private file:// proxy token is resolved before tagging a native ask.

Run with: python3 -B tests/providers/test_delegated_catalog_tagfile.py /absolute/path/to/term-llm
"""

import json
import os
import shutil
import ssl
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread


TOKEN = "sk-tlp-" + "0123456789abcdef" * 4
TAG = "Lab_1.west-2"
MODEL = "fixture/tagged"
PROMPT = "Synthetic file-token prompt."
ANSWER = "Native tagged file-token response."
DISCOVERY = "/_proxy/client/v2/providers"
MOUNT = "/fixture/tagfile/"
CHAT = MOUNT + "chat/completions"


def fixture_tls(root, env):
    openssl = shutil.which("openssl", path=os.defpath)
    if openssl is None:
        raise RuntimeError("OpenSSL is required to create the ephemeral loopback certificate")
    key, cert = root / "fixture.key", root / "fixture.crt"
    subprocess.run(
        [openssl, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
         "-noenc", "-keyout", str(key), "-out", str(cert), "-days", "1",
         "-subj", "/CN=tagfile-fixture", "-addext", "subjectAltName=IP:127.0.0.1",
         "-addext", "basicConstraints=critical,CA:TRUE"],
        cwd=root, env=dict(env, OPENSSL_CONF=os.devnull), stdin=subprocess.DEVNULL,
        capture_output=True, timeout=5, check=True,
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    return context, cert


def check(source):
    discovery = json.dumps({"revision": 1, "providers": [{
        "id": "openrouter", "family": "inference",
        "routes": [{"name": "openrouter", "profile": "openrouter", "local_prefix": MOUNT}],
        "config": {"allowed_models": [MODEL]},
    }]}).encode()
    chunks = [
        {"index": 0, "delta": {"role": "assistant", "content": ANSWER}, "finish_reason": None},
        {"index": 0, "delta": {}, "finish_reason": "stop"},
    ]
    stream = b"".join(b"data: " + json.dumps({
        "id": "chatcmpl-tagfile", "object": "chat.completion.chunk", "model": MODEL,
        "choices": [chunk],
    }).encode() + b"\n\n" for chunk in chunks) + b"data: [DONE]\n\n"
    requests = []

    class Peer(BaseHTTPRequestHandler):
        timeout = 2

        def log_message(self, *_):
            pass

        def respond(self):
            auth = self.headers.get_all("Authorization") == [f"Bearer {TOKEN}.{TAG}"]
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if 0 < length <= 65536 else b""
            operation = (self.command, self.path)
            requests.append((operation, auth, raw))
            status, kind, payload = 404, "application/json", b"{}"
            if not auth:
                status = 401
            elif operation == ("GET", DISCOVERY):
                status, payload = 200, discovery
            elif operation == ("POST", CHAT):
                status, kind, payload = 200, "text/event-stream", stream
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = respond

    with TemporaryDirectory(prefix="a34-tagfile-") as tmp, HTTPServer(("127.0.0.1", 0), Peer) as peer:
        root = Path(tmp).resolve()
        exe, home, empty_path = root / "term-llm", root / "home", root / "bin"
        shutil.copy2(source, exe)
        home.mkdir(mode=0o700)
        empty_path.mkdir()
        env = dict(HOME=str(home), PATH=str(empty_path), TMPDIR=str(root), TERM="dumb",
                   LC_ALL="C.UTF-8", NO_COLOR="1", TERM_LLM_SKIP_UPDATE_CHECK="1",
                   XDG_RUNTIME_DIR=str(home))
        for kind in ("CACHE", "CONFIG", "STATE", "DATA"):
            env[f"XDG_{kind}_HOME"] = str(home / kind.lower())
        config_dir = Path(env["XDG_CONFIG_HOME"]) / "term-llm"
        config_dir.mkdir(parents=True, mode=0o700)
        config = config_dir / "config.yaml"  # Credential files require the standard config path.
        token_file = config_dir / "synthetic-token"
        token_file.touch(mode=0o600)
        token_file.write_text(TOKEN + "\r\n", encoding="ascii")
        token_uri = token_file.as_uri()
        context, cert = fixture_tls(root, env)
        peer.socket = context.wrap_socket(peer.socket, server_side=True)
        env["SSL_CERT_FILE"] = str(cert)
        url = f"https://127.0.0.1:{peer.server_port}"
        config.write_text(f"""default_provider: openrouter
providers:
  openrouter:
    model: {MODEL}
    allowed_models: [{MODEL}]
    base_url: {url}/direct-trap
proxy:
  url: {url}
  token: {token_uri}
  tag: {TAG}
  providers: [openrouter]
""", encoding="utf-8")
        config.chmod(0o600)
        worker = Thread(target=peer.serve_forever, args=(0.02,))
        worker.start()
        try:
            # Without the explicit CA, the self-signed fixture must fail closed.
            untrusted = {k:v for k,v in env.items() if k != "SSL_CERT_FILE"}
            rejected = subprocess.run(
                [str(exe), "ask", "--text", "--no-spinner", "--no-session", "--no-search",
                 "--tools", "none", "-p", f"openrouter:{MODEL}", PROMPT],
                cwd=root, env=untrusted, stdin=subprocess.DEVNULL, capture_output=True, timeout=12,
            )
            assert rejected.returncode and not requests and TOKEN.encode() not in rejected.stderr + rejected.stdout
            result = subprocess.run(
                [str(exe), "ask", "--text", "--no-spinner", "--no-session", "--no-search",
                 "--tools", "none", "-p", f"openrouter:{MODEL}", PROMPT],
                cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=12,
            )
        finally:
            peer.shutdown()
            worker.join()

    for marker in (TOKEN, token_uri, str(token_file)):
        assert marker.encode() not in result.stdout + result.stderr, "credential leaked to CLI output"
        assert all(marker.encode() not in raw for _, _, raw in requests), "credential leaked to body"
    assert [(operation, auth) for operation, auth, _ in requests] == [
        (("GET", DISCOVERY), True), (("POST", CHAT), True),
    ], "expected exactly one tagged discovery and one tagged delegated ask"
    assert result.returncode == 0, f"ask returned {result.returncode}"
    assert result.stdout.strip() == ANSWER.encode(), "unexpected streamed answer"
    body = json.loads(requests[-1][2])
    assert body.get("model") == MODEL and body.get("stream") is True, "incorrect chat payload"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]))
    print("OK: private file token resolved and tagged on native discovery and delegated ask")

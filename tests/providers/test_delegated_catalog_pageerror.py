#!/usr/bin/env python3
"""Delegated model refresh must not publish a catalog before all pages succeed."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading


DISCOVERY = "/_proxy/client/v2/providers"
TOKEN = "synthetic-fixture-token-1234"
BODY_MARKER = b"synthetic-page-error-body"
FAILURES = (
    (403, b'{"error":"' + BODY_MARKER + b'"}'),
    (200, b'{"' + BODY_MARKER + b'":'),
)


def check(exe, work, name, model, suffix, continuation, first_page, key_header):
    work.mkdir()
    env = {"PATH": str(exe.parent), "TERM": "dumb", "NO_COLOR": "1",
           "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
    for key in ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
                "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "TMPDIR"):
        directory = work / key.lower()
        directory.mkdir(mode=0o700)
        env[key] = str(directory)

    mount = f"/fixture/{name}"
    first = mount + suffix
    second = first + continuation
    trace = []
    discovery = {"revision": 1, "providers": [{
        "id": name, "family": "inference", "config": {"allowed_models": [model]},
        "routes": [{"name": name, "profile": name, "local_prefix": mount + "/",
                    "websocket": False}],
    }]}
    replies = {DISCOVERY: (200, json.dumps(discovery).encode()),
               first: (200, json.dumps(first_page).encode())}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self):
            header, value = ("Authorization", f"Bearer {TOKEN}") if self.path == DISCOVERY else (
                key_header, TOKEN)
            authorized = self.headers.get_all(header) == [value]
            trace.append((self.command, self.path, authorized))
            reply = replies.get(self.path) if self.command == "GET" and authorized else None
            status, body = reply if reply is not None else (404, b"{}")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        do_GET = do_HEAD = do_POST = do_CONNECT = respond

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        # Trap attempted direct or external HTTP(S) fallback without forwarding.
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[key] = env[key.lower()] = origin
        env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1"
        config = work / "fixture.yaml"
        config.touch(mode=0o600)
        config.write_text(f"""\
default_provider: {name}
providers:
  {name}:
    type: {name}
    base_url: '{origin}/blocked-direct'
    model: {model}
    allowed_models: [{model}]
proxy:
  url: '{origin}'
  token: '{TOKEN}'
  providers: [{name}]
""", encoding="utf-8")
        expected = [("GET", path, True) for path in (DISCOVERY, first, second)]
        worker = threading.Thread(target=server.serve_forever,
                                  kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        try:
            for status, body in FAILURES:
                replies[second] = status, body
                for options in ((), ("--json",)):
                    label = name, status, options or ("text",)
                    trace.clear()
                    result = subprocess.run(
                        [exe, "--config", config, "models", "--provider", name, "--refresh",
                         *options], cwd=work, env=env, stdin=subprocess.DEVNULL,
                        capture_output=True, timeout=10,
                    )
                    assert trace == expected, (label, "unexpected discovery/catalog request trace")
                    assert result.returncode != 0, (label, "bad second page succeeded")
                    assert not result.stdout, (label, "partial catalog emitted to stdout")
                    assert result.stderr.strip(), (label, "missing error diagnostic")
                    for private in (TOKEN.encode(), BODY_MARKER, model.encode()):
                        assert private not in result.stderr, (label, "diagnostic leaked input")
        finally:
            server.shutdown()
            worker.join()


def main(source):
    with tempfile.TemporaryDirectory(prefix="a34-pageerror-") as tmp:
        root = Path(tmp)
        exe = root / "bin" / "term-llm"
        exe.parent.mkdir()
        shutil.copy2(source, exe)
        gemini = "gemini-fixture-first"
        check(exe, root / "gemini", "gemini", gemini, "/models", "?pageToken=next%2Bpage", {
            "models": [{"name": f"models/{gemini}",
                        "supportedGenerationMethods": ["generateContent"]}],
            "nextPageToken": "next+page",
        }, "X-Goog-Api-Key")
        claude = "claude-fixture-first"
        check(exe, root / "anthropic", "anthropic", claude, "/v1/models?limit=1000",
              f"&after_id={claude}", {
                  "data": [{"id": claude}], "has_more": True, "last_id": claude,
              }, "X-Api-Key")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    main(Path(sys.argv[1]))

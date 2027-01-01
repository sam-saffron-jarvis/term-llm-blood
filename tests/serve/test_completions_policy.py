#!/usr/bin/env python3
"""Check that Blood's A49 startup route honors provider policy without leaks."""

import http.client
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


CHAT = "/audit/v1/chat/completions"
PROMPT = "a49-literal-prompt-not-for-diagnostics"
TOKEN = "a49-literal-fake-proxy-key"
CUSTOM_KEY = "a49-literal-fake-provider-key"
HEADER = "a49-literal-fake-header-value"
ALT_PATH = "/a49-literal-alternate-route"


class Upstream(HTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.connections = []
        self.posts = []

    def get_request(self):
        conn, address = super().get_request()
        self.connections.append(address)
        conn.settimeout(1)
        return conn, address


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 65536:
            self.send_error(400)
            return
        self.server.posts.append(json.loads(self.rfile.read(size)))
        frames = []
        for delta, finish in [({"role": "assistant", "content": "allowed"}, None), ({}, "stop")]:
            chunk = {
                "id": "policy-fixture", "object": "chat.completion.chunk",
                "created": 1, "model": "tiny",
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            }
            frames.append("data: " + json.dumps(chunk) + "\n\n")
        wire = ("".join(frames) + "data: [DONE]\n\n").encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(wire)))
        self.end_headers()
        self.wfile.write(wire)


def call(port, method, path, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=12)
    try:
        args = {} if body is None else {
            "body": json.dumps(body), "headers": {"Content-Type": "application/json"},
        }
        conn.request(method, path, **args)
        with conn.getresponse() as resp:
            return resp.status, resp.getheaders(), resp.read()
    finally:
        conn.close()


def wait_ready(child, port):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        assert child.poll() is None, "Blood exited before policy test readiness"
        try:
            status, _, raw = call(port, "GET", "/audit/healthz")
        except OSError:
            time.sleep(0.02)
            continue
        assert status == 200 and json.loads(raw)["status"] == "ok"
        return
    raise AssertionError("Blood did not become ready for policy test")


def check(binary, label, settings, *, selector="ollama:tiny", allowed=False,
          default="ollama:tiny", upstream_url="{base}/v1", overrides=None, modes=("api",)):
    web = "web" in modes
    with tempfile.TemporaryDirectory(prefix="blood-a49-policy-") as tmp, Upstream() as upstream:
        root = Path(tmp)
        env = {"PATH": "/usr/bin:/bin", "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
        for name in ("HOME", "TMPDIR", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
                     "XDG_STATE_HOME", "XDG_RUNTIME_DIR"):
            directory = root / name
            directory.mkdir(mode=0o700)
            env[name] = str(directory)
        base = f"http://127.0.0.1:{upstream.server_port}"
        for key, value in (overrides or {}).items():
            assert key in {"BLOOD_MODEL", "BLOOD_BASE_URL"}
            env[key] = value.replace("{base}", base).replace("{port}", str(upstream.server_port))
        route = upstream_url.replace("{base}", base).replace("{port}", str(upstream.server_port))
        config = root / "a49-private-fixture.yaml"
        config.write_text(
            f"default_provider: {default}\n"
            "providers:\n"
            "  ollama:\n"
            "    type: openai_compatible\n"
            "    model: tiny\n"
            f"    base_url: {json.dumps(route)}\n"
            + settings.replace("{base}", base),
            encoding="utf-8",
        )
        config.chmod(0o600)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        upstream_thread = threading.Thread(
            target=upstream.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True,
        )
        upstream_thread.start()
        try:
            argv = [binary, "--config", config, "serve", *modes,
                    "--no-auth", "--base-path", "/audit", "--port", str(port)]
            if selector:
                argv += ["--provider", selector]
            with tempfile.TemporaryFile(dir=root) as log, subprocess.Popen(
                argv, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
            ) as child:
                try:
                    wait_ready(child, port)
                    expected_catalog_model = "environment-only" if web else "tiny"
                    status, _, raw = call(port, "GET", "/audit/v1/models")
                    assert status == 200, label
                    advertised_models = [row["id"] for row in json.loads(raw)["data"]]
                    assert advertised_models == [expected_catalog_model], label
                    advertised_model = advertised_models[0]
                    status, _, raw = call(port, "GET", "/audit/v1/providers")
                    assert status == 200 and json.loads(raw)["data"][0]["default_model"] == advertised_model, label
                    replies = [call(port, "POST", CHAT, {
                        "model": "tiny", "messages": [{"role": "user", "content": PROMPT}], "stream": stream,
                    }) for stream in ((False,) if allowed else (False, True))]
                    if web:
                        status, _, _ = call(port, "POST", CHAT, {
                            "model": advertised_model, "messages": [{"role": "user", "content": PROMPT}],
                        })
                        assert status == 400, label
                        status, _, raw = call(port, "POST", "/audit/v1/responses", {
                            "model": advertised_model, "stream": True, "no_project": True,
                            "input": [{"type": "message", "role": "user", "content": "legacy fixture"}],
                        })
                        assert status == 200 and b'"type":"response.completed"' in raw, label
                        assert b'"delta":"allowed"' in raw, label
                finally:
                    if child.poll() is None:
                        child.terminate()
                        try:
                            child.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            child.kill()
                            child.wait(timeout=2)
                log.seek(0)
                logs = log.read(65537)
        finally:
            upstream.shutdown()
            upstream_thread.join(timeout=2)

        if allowed:
            status, _, raw = replies[0]
            assert status == 200, label
            completion = json.loads(raw)
            assert completion["model"] == "tiny", label
            assert completion["choices"][0]["message"]["content"] == "allowed", label
            expected_models = ["tiny", "environment-only"] if web else ["tiny"]
            assert len(upstream.connections) == len(upstream.posts) == len(expected_models), label
            assert [post["model"] for post in upstream.posts] == expected_models, label
            return None

        # Count TCP accepts, not only recognized POSTs: even a probe, wrong
        # path or attempted proxy discovery on this fixture violates policy.
        # Inspect the backlog as well, since shutdown can win the accept race.
        upstream.socket.setblocking(False)
        try:
            pending, _ = upstream.socket.accept()
        except BlockingIOError:
            pass
        else:
            pending.close()
            raise AssertionError(f"{label}: queued connection to configured loopback")
        assert not upstream.connections, f"{label}: contacted configured loopback"
        assert len(logs) <= 65536, f"{label}: excessive output"
        for status, headers, raw in replies:
            assert status == 503, (label, status)
            content_type = next((v for k, v in headers if k.lower() == "content-type"), "")
            assert content_type.startswith("application/json"), label
            error = json.loads(raw)["error"]
            assert error["type"] == "server_error" and error["message"], label
            output = logs + repr(headers).encode("utf-8") + raw
            for marker in (PROMPT, TOKEN, CUSTOM_KEY, HEADER, ALT_PATH, base, str(config)):
                assert marker.encode("utf-8") not in output, f"{label}: leaked fixture data"
        assert replies[0][2] == replies[1][2], f"{label}: inconsistent refusal"
        return replies[0][2]


def main(binary):
    check(binary, "allowlisted", "    allowed_models: [tiny]\n", allowed=True)
    denied = check(binary, "not allowlisted", "    allowed_models: [another-model]\n")
    inherited = check(binary, "inherited inline not allowlisted", "    allowed_models: [another-model]\n",
                      selector="ollama")
    assert inherited == denied
    assert check(binary, "disabled non-inline provider", "    enabled: false\n",
                 selector=None, default="ollama") == denied
    assert check(binary, "unsupported HTTPS URL", "", selector=None, default="ollama",
                 upstream_url="https://127.0.0.1:{port}/v1") == denied
    check(binary, "headless ignores environment model and URL", "", selector=None, default="ollama",
          allowed=True, overrides={"BLOOD_MODEL": "environment-only", "BLOOD_BASE_URL": "https://127.0.0.1:{port}/v1"})
    for modes in (("web",), ("web", "api")):
        check(binary, f"{' '.join(modes)} advertises the Responses model without overriding Chat Completions",
              "", selector=None, default="ollama", allowed=True, modes=modes,
              overrides={"BLOOD_MODEL": "environment-only", "BLOOD_BASE_URL": "{base}/v1"})
    cases = {
        "disabled provider": "    enabled: false\n",
        "global proxy": f"proxy:\n  url: {{base}}{ALT_PATH}\n  token: {TOKEN}\n  providers: [ollama]\n",
        "scoped proxy": f"    proxy:\n      url: {{base}}{ALT_PATH}\n      token: {TOKEN}\n",
        "custom headers": f"    headers:\n      X-A49-Fixture: {HEADER}\n",
        "custom key": f"    api_key: {CUSTOM_KEY}\n",
        "alternate url": f"    url: {{base}}{ALT_PATH}\n",
    }
    for label, settings in cases.items():
        refusal = check(binary, label, settings)
        assert refusal == denied, f"{label}: policy-specific response"
    print("OK: A49 provider policy admits only the supported route and refuses without traffic or leaks")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    main(sys.argv[1])

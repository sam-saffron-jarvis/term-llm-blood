#!/usr/bin/env python3
"""Blood's eight terminal replay slots are FIFO and process-local."""

import http.client
import json
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote


HOST = "127.0.0.1"
MOUNT = "/rejoin"
RESPONSES = "/v1/responses"
TIMEOUT = 8
PROMPTS = [f"retention-{i}" for i in range(9)]


def chunk(text):
    choice = {
        "index": 0,
        "delta": {"content": text} if text is not None else {},
        "finish_reason": None if text is not None else "stop",
    }
    data = {"id": "chatcmpl-local", "object": "chat.completion.chunk", "model": "tiny", "choices": [choice]}
    return f"data: {json.dumps(data)}\n\n".encode()


@contextmanager
def upstream():
    gates = {prompt: threading.Event() for prompt in PROMPTS}
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            prompt = body["messages"][-1]["content"]
            calls.append(prompt)
            if prompt not in gates:
                self.send_error(400)
                return
            first = chunk("answer ")
            rest = chunk(prompt) + chunk(None) + b"data: [DONE]\n\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(first) + len(rest)))
            self.end_headers()
            try:
                self.wfile.write(first)
                self.wfile.flush()
                # At least one actual output delta must reach the client before stop.
                if gates[prompt].wait(TIMEOUT):
                    self.wfile.write(rest)
                    self.wfile.flush()
            except OSError:
                pass

    with ThreadingHTTPServer((HOST, 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port, gates, calls
        finally:
            for gate in gates.values():
                gate.set()
            server.shutdown()
            thread.join(timeout=TIMEOUT)


def configure(home, port):
    config = home / "config" / "term-llm" / "config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text(
        "serve:\n  projects:\n    enabled: false\n"
        "default_provider: ollama\nproviders:\n  ollama:\n"
        "    type: openai_compatible\n    model: tiny\n    api_key: fixture\n"
        f"    base_url: http://{HOST}:{port}/v1\n",
        encoding="utf-8",
    )
    return {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_DATA_HOME": str(home / "data"),
        "XDG_CACHE_HOME": str(home / "cache"),
        "XDG_STATE_HOME": str(home / "state"),
        "TMPDIR": str(home),
        "PATH": "/usr/bin:/bin",
        "TERM": "dumb",
        "TERM_LLM_SKIP_UPDATE_CHECK": "1",
    }


@contextmanager
def serve(binary, home, env):
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        port = sock.getsockname()[1]
    with tempfile.TemporaryFile(dir=home) as log:
        proc = subprocess.Popen(
            [binary, "serve", "web", "--no-auth", "--port", str(port), "--base-path", MOUNT],
            cwd=home, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + TIMEOUT
            while proc.poll() is None and time.monotonic() < deadline:
                try:
                    with socket.create_connection((HOST, port), timeout=0.2):
                        break
                except OSError:
                    time.sleep(0.02)  # Startup polling only; turn progression uses gates.
            else:
                log.seek(0)
                raise AssertionError(("serve did not listen", proc.poll(), log.read(2048)))
            yield port
        finally:
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)


@contextmanager
def request(port, path, sid="", body=None):
    headers = {"X-Term-LLM-UI-Version": "fixture"}
    if sid:
        headers["X-Term-LLM-Session-ID"] = sid
    method = "GET"
    if body is not None:
        method = "POST"
        headers["Content-Type"] = "application/json"
        body = json.dumps(body)
    conn = http.client.HTTPConnection(HOST, port, timeout=TIMEOUT)
    try:
        conn.request(method, MOUNT + path, body, headers)
        with conn.getresponse() as response:
            yield response
    finally:
        conn.close()


def data_events(response):
    for line in iter(response.readline, b""):
        if line.startswith(b"data: "):
            data = line[6:].rstrip(b"\r\n")
            yield data if data == b"[DONE]" else json.loads(data)


def complete(port, prompt, gate):
    body = {"stream": True, "input": prompt, "agent": "", "no_project": True, "client_message_id": prompt}
    with request(port, RESPONSES, body=body) as response:
        assert response.status == 200, (response.status, response.read())
        rid, sid = response.getheader("X-Response-ID"), response.getheader("X-Session-ID")
        assert rid and sid, response.getheaders()
        stream = data_events(response)
        events = []
        for event in stream:
            assert event != b"[DONE]", events
            events.append(event)
            if event["type"] == "response.output_text.delta":
                assert event["delta"] == "answer ", event
                gate.set()
                break
        else:
            raise AssertionError(("no pre-release delta", events))
        events.extend(stream)
    assert events[-1] == b"[DONE]" and events.count(b"[DONE]") == 1, events
    assert events[-2]["type"] == "response.completed" and events[-2]["response"]["id"] == rid, events
    assert "".join(event["delta"] for event in events[:-1] if event["type"] == "response.output_text.delta") == f"answer {prompt}", events
    return rid, sid, events[:-1]


def response_path(rid):
    return f"{RESPONSES}/{quote(rid, safe='')}"


def retained(port, run):
    rid, sid, events = run
    path = response_path(rid)
    after = events[0]["sequence_number"]
    last = events[-1]["sequence_number"]
    with request(port, path, sid) as response:
        body = response.read()
        assert response.status == 200, (path, response.status, body)
        state = json.loads(body)
        assert (state["id"], state["session_id"], state["status"], state["last_sequence_number"]) == (rid, sid, "completed", last), state
    with request(port, f"{path}/events?after={after}", sid) as response:
        assert response.status == 200, (path, response.status, response.read())
        assert response.getheader("X-Term-LLM-Response-Status") == "completed", response.getheaders()
        assert response.getheader("X-Term-LLM-Replay-Through") == str(last), response.getheaders()
        assert list(data_events(response)) == events[1:] + [b"[DONE]"]


def missing(port, run):
    rid, sid, _ = run
    path = response_path(rid)
    for target in (path, path + "/events?after=0"):
        with request(port, target, sid) as response:
            assert response.status == 404, (target, response.status, response.read())


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/blood-cli")
    with tempfile.TemporaryDirectory() as directory, upstream() as (provider, gates, calls):
        home = Path(directory)
        env = configure(home, provider)
        with serve(sys.argv[1], home, env) as port:
            runs = [complete(port, prompt, gates[prompt]) for prompt in PROMPTS[:8]]
            retained(port, runs[0])
            last = PROMPTS[-1]
            runs.append(complete(port, last, gates[last]))
            assert len({rid for rid, _, _ in runs}) == len(PROMPTS), runs
            missing(port, runs[0])
            retained(port, runs[1])
            retained(port, runs[-1])
        with serve(sys.argv[1], home, env) as port:
            _, sid, _ = runs[-1]
            # The same home still serves saved sessions, but not the replay registry.
            with request(port, f"/v1/sessions/{quote(sid, safe='')}", sid) as response:
                assert response.status == 200, (response.status, response.read())
            missing(port, runs[-1])
        assert calls == PROMPTS, calls
    print("OK: terminal replay evicts FIFO at eight records and does not survive restart")


if __name__ == "__main__":
    main()

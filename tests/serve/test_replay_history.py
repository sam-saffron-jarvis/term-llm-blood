"""Exercise Blood web replay and durable continuation against a gated local provider."""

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
from urllib.parse import quote, urlencode

HOST = "127.0.0.1"
BASE = "/rejoin"
FIRST = "Remember the violet compass."
FAILED = "This turn will fail."
SECOND = "Remember the amber lantern too."
THIRD = "What did I tell you to remember?"
START, END = "I remember ", "the violet compass."
ANSWERS = {FIRST: START + END, SECOND: "I remember the amber lantern.", THIRD: "The compass and the lantern."}


def chunk(text):
    choice = dict(index=0, delta={"content": text} if text else {}, finish_reason=None if text else "stop")
    data = dict(id="chatcmpl-history", object="chat.completion.chunk", model="tiny", choices=[choice])
    return b"data: " + json.dumps(data).encode() + b"\n\n"


@contextmanager
def provider(posts, release, release_failure):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            history = [(m["role"], m["content"]) for m in body["messages"] if m["role"] != "system"]
            posts.append(history)
            prompt = history[-1][1]
            if prompt == FAILED:
                if not release_failure.wait(timeout=20):
                    return
                error = b'{"error":{"message":"synthetic provider failure"}}'
                self.send_response(503)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(error)))
                self.end_headers()
                self.wfile.write(error)
                return

            head = chunk(START) if prompt == FIRST else b""
            parts = [{"type": "reasoning", "text": "not visible"},
                     {"type": "text", "text": "the violet "},
                     {"type": "text", "text": "compass."}]
            tail = chunk(parts if prompt == FIRST else ANSWERS[prompt]) + chunk(None) + b"data: [DONE]\n\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(head) + len(tail)))
            self.end_headers()
            try:
                if head:
                    self.wfile.write(head)
                    self.wfile.flush()
                    if not release.wait(timeout=20):
                        return
                self.wfile.write(tail)
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass

    with ThreadingHTTPServer((HOST, 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            release.set()
            release_failure.set()
            server.shutdown()
            thread.join(timeout=2)


@contextmanager
def web(binary, home, env):
    with socket.socket() as listener:
        listener.bind((HOST, 0))
        port = listener.getsockname()[1]
    args = [binary, "serve", "web", "--no-auth", "--port", str(port), "--base-path", BASE]
    with tempfile.TemporaryFile(dir=home) as log:
        with subprocess.Popen(args, cwd=home, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log) as child:
            try:
                deadline = time.monotonic() + 6
                while time.monotonic() < deadline and child.poll() is None:
                    try:
                        with socket.create_connection((HOST, port), timeout=0.15):
                            break
                    except OSError:
                        time.sleep(0.025)
                else:
                    log.seek(0)
                    raise AssertionError(("web listener did not start", child.poll(), log.read(1000)))
                yield port
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait(timeout=3)


@contextmanager
def request(port, path, *, payload=None, sid=None, sse=False):
    headers = {"Accept": "text/event-stream" if sse else "application/json"}
    if sid:
        headers["X-Term-LLM-Session-ID"] = sid
    if payload is not None:
        headers["Content-Type"] = "application/json"
    conn = http.client.HTTPConnection(HOST, port, timeout=6)
    try:
        conn.request("GET" if payload is None else "POST", BASE + path,
                     None if payload is None else json.dumps(payload), headers)
        with conn.getresponse() as response:
            assert response.status == 200, (path, response.status, response.read(500))
            if sse:
                assert response.getheader("Content-Type", "").startswith("text/event-stream")
            yield response
    finally:
        conn.close()


def send(port, text, client, *, sid=None, previous=None):
    message = dict(type="message", role="user", client_message_id=client, content=text)
    payload = dict(stream=True, agent="", client_message_id=client, input=[message])
    if previous:
        payload["previous_response_id"] = previous
    return request(port, "/v1/responses", payload=payload, sid=sid, sse=True)


def frames(response):
    for line in iter(response.readline, b""):
        if line.startswith(b"data: "):
            raw = line[6:].strip()
            yield raw if raw == b"[DONE]" else json.loads(raw)


def terminal(response, event_type):
    data = list(frames(response))
    assert data and data[-1] == b"[DONE]" and data.count(b"[DONE]") == 1, data
    items = data[:-1]
    outcomes = {"response.completed", "response.failed", "response.cancelled"}
    assert [event["type"] for event in items if event["type"] in outcomes] == [event_type], items
    assert items[-1]["type"] == event_type, items
    return items


def deltas(items):
    return "".join(event["delta"] for event in items if event["type"] == "response.output_text.delta")


def snapshot(port, sid, rid, turns, active_rid=None):
    state_path = f"/v1/sessions/{quote(sid, safe='')}/state"
    with request(port, state_path, sid=sid) as response:
        state = json.load(response)
    query = urlencode(dict(selected_only=1, include_transcript=1, include_widget_status=1, selected_session=sid))
    with request(port, f"/v1/sessions?{query}") as response:
        selected = json.load(response)
    assert selected["selected_session"]["id"] == sid, selected
    messages = selected["selected_transcript"]["bodies"]["messages"]
    expected = [(role, text) for prompt, answer, _, _ in turns for role, text in (("user", prompt), ("assistant", answer))]
    assert [(m["role"], "".join(part["text"] for part in m["parts"])) for m in messages] == expected, messages
    assert [m["client_message_id"] for m in messages[::2]] == [client for _, _, client, _ in turns]
    assert [m["response_id"] for m in messages[1::2]] == [response_id for _, _, _, response_id in turns]
    assert state["active_run"] is (active_rid is not None) and state["lastResponseId"] == rid, state
    assert state.get("active_response_id") == active_rid, state
    assert state["transcript_rev"] == len(expected), state
    return messages


def complete(port, sid, previous, prompt, client):
    with send(port, prompt, client, sid=sid, previous=previous) as response:
        assert response.getheader("X-Session-ID") == sid
        rid = response.getheader("X-Response-ID")
        assert rid and rid != previous, rid
        items = terminal(response, "response.completed")
    assert items[-1]["response"]["id"] == rid and deltas(items) == ANSWERS[prompt], items
    return rid


def main(binary):
    posts, release, release_failure = [], threading.Event(), threading.Event()
    with tempfile.TemporaryDirectory() as temp, provider(posts, release, release_failure) as upstream:
        home = Path(temp)
        env = dict(PATH="/usr/bin:/bin", HOME=temp, TMPDIR=temp, TERM_LLM_SKIP_UPDATE_CHECK="1")
        for name in ("CONFIG", "DATA", "STATE", "CACHE", "RUNTIME"):
            folder = home / name.lower()
            folder.mkdir(mode=0o700)
            env[f"XDG_{name}_HOME" if name != "RUNTIME" else "XDG_RUNTIME_DIR"] = str(folder)
        config = home / "config/term-llm/config.yaml"
        config.parent.mkdir()
        config.write_text(
            "default_provider: ollama\nproviders:\n  ollama:\n    type: openai_compatible\n"
            f"    model: tiny\n    base_url: http://{HOST}:{upstream}/v1\n    api_key: fixture\n",
            encoding="utf-8",
        )
        with web(binary, home, env) as port:
            with send(port, FIRST, "first") as response:
                sid = response.getheader("X-Session-ID")
                rid = response.getheader("X-Response-ID")
                assert sid and rid, (sid, rid)
                for event in frames(response):
                    assert event != b"[DONE]", "initial stream ended before its first delta"
                    if event["type"] == "response.output_text.delta":
                        assert event["delta"] == START, event
                        cursor = event["sequence_number"]
                        break
                else:
                    raise AssertionError("missing initial delta")
            run = f"/v1/responses/{quote(rid, safe='')}"
            with request(port, run, sid=sid) as response:
                active = json.load(response)
            assert (active["status"], active["id"], active["session_id"]) == ("in_progress", rid, sid), active
            with request(port, f"{run}/events?after={cursor}", sid=sid, sse=True) as response:
                release.set()
                items = terminal(response, "response.completed")
            assert items[-1]["response"]["id"] == rid and deltas(items) == END, items
            with request(port, f"{run}/events?after={cursor}", sid=sid, sse=True) as response:
                replay = terminal(response, "response.completed")
            assert replay == items and deltas(replay) == END, replay
            assert posts == [[("user", FIRST)]], posts

            saved = [(FIRST, ANSWERS[FIRST], "first", rid)]
            before = snapshot(port, sid, rid, saved)
            with send(port, FAILED, "failed", sid=sid, previous=rid) as response:
                failed_rid = response.getheader("X-Response-ID")
                assert failed_rid and failed_rid != rid, failed_rid
                assert snapshot(port, sid, rid, saved, active_rid=failed_rid) == before
                release_failure.set()
                terminal(response, "response.failed")
            assert snapshot(port, sid, rid, saved) == before
            second = complete(port, sid, rid, SECOND, "second")
            saved.append((SECOND, ANSWERS[SECOND], "second", second))
            before_restart = snapshot(port, sid, second, saved)

        with web(binary, home, env) as port:
            assert snapshot(port, sid, second, saved) == before_restart
            third = complete(port, sid, second, THIRD, "third")
            assert len({rid, failed_rid, second, third}) == 4
            saved.append((THIRD, ANSWERS[THIRD], "third", third))
            snapshot(port, sid, third, saved)

        first_pair = [("user", FIRST), ("assistant", ANSWERS[FIRST])]
        assert posts == [
            [("user", FIRST)],
            first_pair + [("user", FAILED)],
            first_pair + [("user", SECOND)],
            first_pair + [("user", SECOND), ("assistant", ANSWERS[SECOND]), ("user", THIRD)],
        ], posts


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/blood-cli")
    main(sys.argv[1])
    print("OK: reconnect committed once; failed turn did not advance history; restart preserved continuation")

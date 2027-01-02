#!/usr/bin/env python3
"""A structured refusal changes a web session before the target sees input."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlencode
import http.client

from chatgpt_driver import sse_chunks


def stream(*events):
    return b"".join(sse_chunks(events))


def refused():
    return stream({"type": "response.output_text.delta", "delta": "discard this"},
                  {"type": "response.failed", "response": {"error": {
                      "code": "cyber_policy", "message": "synthetic refusal"}}})


def answer(text):
    return stream({"type": "response.output_text.delta", "delta": text},
                  {"type": "response.completed", "response": {"status": "completed", "output": []}})


def frames(raw):
    return [json.loads(line[6:]) for line in raw.splitlines()
            if line.startswith(b"data: {")]


def check(binary, rule, key="fixture-key", outcome="completed"):
    sent = []
    target_started, release = threading.Event(), threading.Event()

    class Peer(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            side = self.path.split("/")[1]
            sent.append((side, request))
            if side == "target" and len(sent) == 2:
                target_started.set()
                release.wait(10)
            data = refused() if side == "source" or (outcome == "target_refused" and len(sent) == 2) else answer("target answer")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with tempfile.TemporaryDirectory(prefix="web-handover-") as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Peer) as peer:
        thread = threading.Thread(target=peer.serve_forever, daemon=True, kwargs={"poll_interval": .02})
        thread.start()
        root = Path(tmp).resolve()
        cfg = root / "config.yaml"
        cfg.write_text(f"""default_provider: primary
sessions:
  enabled: true
  path: {root}/sessions.db
providers:
  primary:
    type: openai
    model: old
    base_url: http://127.0.0.1:{peer.server_port}/source/v1
    api_key: fixture-key
    on_refusal: {rule}
  backup:
    type: openai
    model: new
    base_url: http://127.0.0.1:{peer.server_port}/target/v1
    api_key: {key}
""")
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        env = {"HOME": str(root), "XDG_CONFIG_HOME": str(root), "XDG_DATA_HOME": str(root), "PATH": "/usr/bin:/bin"}

        def request(method, path, data=None, headers=None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
            conn.request(method, "/fixture" + path, json.dumps(data) if data is not None else None,
                         {"Content-Type": "application/json", "X-Term-LLM-UI-Version": "fixture", **(headers or {})})
            return conn, conn.getresponse()

        def get(path):
            conn, reply = request("GET", path)
            try:
                assert reply.status == 200, (path, reply.status, reply.read())
                return json.loads(reply.read())
            finally:
                conn.close()

        with subprocess.Popen([binary, "--config", str(cfg), "serve", "web", "--no-auth", "--base-path", "/fixture", "--port", str(port)],
                              cwd=root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                              start_new_session=True) as proc:
            try:
                for _ in range(150):
                    try:
                        get("/v1/health")
                        break
                    except ConnectionRefusedError:
                        assert proc.poll() is None, proc.stderr.read()
                        time.sleep(.02)
                if outcome == "commit_failed":
                    with sqlite3.connect(root / "sessions.db") as db:
                        db.execute("CREATE TRIGGER fail_switch BEFORE UPDATE OF model ON sessions "
                                   "WHEN NEW.model='new' BEGIN SELECT RAISE(ABORT,'fixture failed commit'); END")
                payload = {"stream": True, "input": [{"type": "message", "role": "user", "content": "original question"}]}
                conn, reply = request("POST", "/v1/responses", payload)
                sid, rid = [reply.getheader(key) for key in ("X-Session-ID", "X-Response-ID")]
                assert reply.status == 200 and sid and rid, (reply.status, reply.read())
                if rule != "backup" or key != "fixture-key" or outcome == "commit_failed":
                    events = frames(reply.read())
                    conn.close()
                    assert events[-1]["type"] == "response.failed", events
                    if outcome == "commit_failed":
                        assert events[-1]["error"]["message"] == "model switch boundary was not durably persisted", events
                    else:
                        assert "synthetic refusal" in events[-1]["error"]["message"], events
                        assert ("refusal handover failed" in events[-1]["error"]["message"]) == (rule == "backup"), events
                    with sqlite3.connect(root / "sessions.db") as db:
                        # Matching Go, the first turn's user message and session persist on primary/old
                        # before the refusal; a failed/blocked switch never mutates it to backup/new.
                        assert db.execute("SELECT provider_key,model FROM sessions").fetchall() == [("primary", "old")]
                    assert [side for side, _ in sent] == ["source"], sent
                    assert not any(event["type"] == "response.model_switch" for event in events), events
                    return
                assert target_started.wait(5), sent
                state = get(f"/v1/sessions/{sid}/state")
                assert (state["provider"], state["model"]) == ("backup", "new"), state
                checkpoint = get(f"/v1/responses/{rid}")
                assert checkpoint["model"] == "new" and checkpoint["recovery"]["messages"][0]["role"] == "model-swap", checkpoint
                conn.close()
                replay_conn, replay = request("GET", f"/v1/responses/{rid}/events?after=0")
                release.set()
                events = frames(replay.read())
                replay_conn.close()
                [switch] = [event for event in events if event["type"] == "response.model_switch"]
                expected = "response.failed" if outcome == "target_refused" else "response.completed"
                assert events[-1]["type"] == expected, events
                assert switch["refusal"] == {"type": "cyber", "code": "cyber_policy", "message": "synthetic refusal"}, switch
                selected = urlencode(dict(selected_only=1, include_transcript=1, selected_session=sid))
                rows = get(f"/v1/sessions?{selected}")["selected_transcript"]["bodies"]["messages"]
                assert [row["role"] for row in rows] == (["user", "event", "event"] if outcome == "target_refused" else ["user", "event", "assistant"]), rows
                assert rows[1]["parts"][0]["model_swap"]["boundary_id"] == switch["boundary_id"], rows
                if outcome == "target_refused":
                    assert rows[2]["parts"][0]["type"] == "error", rows
                if outcome == "completed":
                    assert rows[2]["parts"][0]["text"] == "target answer", rows
                with sqlite3.connect(root / "sessions.db") as db:
                    assert db.execute("SELECT provider_key,model FROM sessions").fetchall() == [("backup", "new")]
                    assert db.execute("SELECT role FROM messages ORDER BY sequence").fetchall() == [(row["role"],) for row in rows]
                payload["input"][0]["content"] = "follow up"
                conn, reply = request("POST", "/v1/responses", payload, {"X-Term-LLM-Session-ID": sid})
                assert frames(reply.read())[-1]["type"] == "response.completed"
                conn.close()
                assert [side for side, _ in sent] == ["source", "target", "target"], sent
                assert all(req["model"] == "new" and "original question" in json.dumps(req) for _, req in sent[1:]), sent
                assert all("discard this" not in json.dumps(req) and "synthetic refusal" not in json.dumps(req) for _, req in sent[1:]), sent
            finally:
                release.set()
                proc.terminate()
                proc.wait(5)
                peer.shutdown()
                thread.join()


if __name__ == "__main__":
    for rule, key in [("backup", "fixture-key"), ("{policy: backup}", "fixture-key"), ("backup", "''")]:
        check(sys.argv[1], rule, key)
    for outcome in ("commit_failed", "target_refused"):
        check(sys.argv[1], "backup", outcome=outcome)
    print("OK: switch is durable before target and replayable; a failed commit, unmatched or unavailable route sends nothing")

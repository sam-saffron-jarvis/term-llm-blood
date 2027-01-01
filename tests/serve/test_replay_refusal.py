#!/usr/bin/env python3
"""A50: a reattached Web Responses stream preserves visible refusals."""
from contextlib import closing
import json
from pathlib import Path
import socket
import sys
from threading import Event
from urllib.parse import urlencode

from completions_fixture import Scenario
from test_replay_journey import DELTA, HEADERS, events


BASE = "/team/rejoin"
PROMPT = "Trigger a synthetic provider refusal"
CLIENT = "fixture-rejoin-refusal"
HEAD = "My answer: "
ONLY = "I cannot help with that. "
MIRRORED = "Here is the provider's explanation."
TAIL = ONLY + MIRRORED


def chunk(delta, finish=None):
    event = {
        "id": "chatcmpl-fixture-refusal", "object": "chat.completion.chunk", "model": "tiny",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return ("data: " + json.dumps(event) + "\n\n").encode()


def read_run(response, rid):
    received = list(events(response))
    assert received and received[-1] is None and received.count(None) == 1, received
    frames = received[:-1]
    assert "".join(frame["delta"] for frame in frames if frame["type"] == DELTA) == TAIL, frames
    assert frames[-1]["type"] == "response.completed", frames
    assert frames[-1]["response"]["id"] == rid, frames[-1]
    return frames


def check(binary):
    release = Event()
    first = chunk({"role": "assistant", "content": HEAD})
    tail = (chunk({"refusal": ONLY}) + chunk({"content": MIRRORED, "refusal": MIRRORED}, "stop")
            + b"data: [DONE]\n\n")

    def respond(handler, _body):
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Content-Length", str(len(first) + len(tail)))
        handler.end_headers()
        handler.wfile.write(first)
        handler.wfile.flush()
        if release.wait(timeout=20):
            handler.wfile.write(tail)
            handler.wfile.flush()

    with Scenario(binary, modes=("web",), base=BASE, respond=respond) as app:
        try:
            payload = {"stream": True, "client_message_id": CLIENT, "input": [
                {"type": "message", "role": "user", "content": PROMPT, "client_message_id": CLIENT},
            ]}
            conn, original = app.open("POST", BASE + "/v1/responses", payload, headers=HEADERS)
            with closing(conn), closing(original):
                assert original.status == 200, original.status
                sid, rid = (original.getheader(key) for key in ("X-Session-ID", "X-Response-ID"))
                assert sid and rid, original.headers
                for event in events(original):
                    assert event is not None, "stream ended before the initial delta"
                    if event["type"] == DELTA:
                        assert event["delta"] == HEAD, event
                        cursor = event["sequence_number"]
                        break
                else:
                    raise AssertionError("missing initial delta")
                if conn.sock is not None:
                    conn.sock.shutdown(socket.SHUT_RDWR)

            path = f"{BASE}/v1/responses/{rid}/events?after={cursor}"
            conn, resumed = app.open("GET", path, headers=HEADERS)
            with closing(conn), closing(resumed):
                assert resumed.status == 200, resumed.status
                assert resumed.getheader("X-Term-LLM-Response-Status") == "in_progress"
                assert resumed.getheader("X-Term-LLM-Replay-Through") == str(cursor)
                release.set()
                live = read_run(resumed, rid)

            conn, replay = app.open("GET", path, headers=HEADERS)
            with closing(conn), closing(replay):
                assert replay.status == 200, replay.status
                assert replay.getheader("X-Term-LLM-Response-Status") == "completed"
                assert read_run(replay, rid) == live

            query = urlencode(dict(selected_only=1, include_transcript=1, selected_session=sid))
            status, _, body = app.request("GET", f"{BASE}/v1/sessions?{query}")
            assert status == 200, status
            messages = json.loads(body)["selected_transcript"]["bodies"]["messages"]
            actual = [(m["role"], "".join(part["text"] for part in m["parts"])) for m in messages]
            assert actual == [("user", PROMPT), ("assistant", HEAD + TAIL)], messages
            assert messages[1]["response_id"] == rid, messages
            assert len(app.posts) == 1, "reattaching issued another upstream request"
        finally:
            release.set()


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(sys.argv[1])
    print("OK: live refusal and replay each show one copy; normal completion saved it")

#!/usr/bin/env python3
"""A50: reconnect to one gated answer with the same fixture on both CLIs."""
from contextlib import closing
import json
from pathlib import Path
import socket
import sys
import time

from web_replay_fixture import Scenario


HEADERS = {"X-Term-LLM-UI-Version": "fixture", "Accept": "text/event-stream"}
DELTA = "response.output_text.delta"
A, B, C = "first ", "second ", "third"


def events(response):
    fields = {}
    for line in iter(response.readline, b""):
        if line.startswith(b":"):
            continue
        key, sep, value = line.rstrip(b"\r\n").partition(b":")
        if sep:
            fields[key] = value.lstrip(b" ")
        elif not line.strip() and fields:
            data = fields.pop(b"data")
            if data == b"[DONE]":
                assert b"id" not in fields, fields
                yield None
            else:
                event = json.loads(data)
                kind, seq = fields[b"event"].decode(), int(fields[b"id"])
                assert event.setdefault("type", kind) == kind, event
                assert event.setdefault("sequence_number", seq) == seq, event
                yield event
            fields.clear()
    assert not fields, "incomplete SSE frame"


def snapshot(app, path):
    try:
        conn, response = app.request("GET", path)
    except TimeoutError as exc:
        raise AssertionError("GET response state did not return HTTP 200 while the answer was gated") from exc
    with closing(conn), closing(response):
        assert response.status == 200, ("GET response state", response.status)
        return json.loads(response.read())


def check(binary):
    with Scenario(binary) as app:
        client = "fixture-rejoin"
        payload = {"stream": True, "client_message_id": client, "input": [
            {"type": "message", "role": "user", "content": "Give a delayed answer",
             "client_message_id": client},
        ]}
        conn, original = app.request("POST", "/v1/responses", payload, HEADERS)
        with closing(conn), closing(original):
            assert original.status == 200, original.status
            rid = original.getheader("X-Response-ID")
            sid = original.getheader("X-Session-ID")
            assert rid and sid, original.headers
            turn = app.next_request()
            turn.send(A)
            seen = []
            try:
                for event in events(original):
                    kind = event.get("type") if event else "DONE"
                    seen.append(kind)
                    if kind == DELTA:
                        first = event
                        break
                else:
                    raise AssertionError(f"no first delta; received {seen}")
            except TimeoutError as exc:
                raise AssertionError(f"timed out waiting for first delta; received {seen}") from exc
            assert first["delta"] == A, first
            after = first["sequence_number"]
            if conn.sock is not None:
                conn.sock.shutdown(socket.SHUT_RDWR)
        path = f"/v1/responses/{rid}"
        active = snapshot(app, path)
        assert (active["id"], active["session_id"], active["status"]) == (rid, sid, "in_progress")
        assert not turn.peer_closed.is_set(), "disconnect stopped the provider"
        turn.send(B)
        deadline = time.monotonic() + 5
        while True:
            active = snapshot(app, path)
            assert active["status"] == "in_progress", active
            recovery = active["recovery"]
            if any(m.get("content") == A + B for m in recovery["messages"]):
                break
            assert time.monotonic() < deadline, "B did not reach the recovery checkpoint"
            time.sleep(0.02)  # Poll the checkpoint, not upstream timing.
        conn, replay = app.request("GET", f"{path}/events?after={after}", headers=HEADERS)
        with closing(conn), closing(replay):
            assert replay.status == 200, replay.status
            assert replay.getheader("X-Term-LLM-Response-Status") == "in_progress"
            through = int(replay.getheader("X-Term-LLM-Replay-Through"))
            assert through > after
            turn.send(C)
            turn.finish()
            received = list(events(replay))
        assert received[-1] is None and received.count(None) == 1, received
        seqs = [e["sequence_number"] for e in received[:-1]]
        assert seqs == list(range(after + 1, seqs[-1] + 1)), seqs
        deltas = [e for e in received[:-1] if e.get("type") == DELTA]
        assert [e["delta"] for e in deltas] == [B, C], deltas
        assert deltas[0]["sequence_number"] <= through < deltas[1]["sequence_number"]
        completed, = [e for e in received[:-1] if e.get("type") == "response.completed"]
        # Go separately identifies the durable transcript anchor inside response.
        assert completed.get("response_id", completed["response"]["id"]) == rid, completed
        terminal = snapshot(app, path)
        assert terminal["id"] == rid and terminal["status"] == "completed", terminal
        assert len(app.posts) == 1, "reattach issued a duplicate upstream request"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(sys.argv[1])
    print("OK: one upstream POST; replayed B and live C on the same response")

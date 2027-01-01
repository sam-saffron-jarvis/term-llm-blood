#!/usr/bin/env python3
"""Blood replay window: python3 -B tests/serve/test_replay_cursor.py /absolute/path/to/term-llm."""

from contextlib import ExitStack, contextmanager
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from queue import Queue
import sys
from threading import Thread

from web_fixture import Web


MOUNT = "/cursor"
WINDOW = 128
FIRST = "first|"
PIECES = [f"word-{i:03d}|" for i in range(WINDOW + 16)]
TAIL = ("omit|", "keep|", "end|")
MAX_CURSOR = (1 << 63) - 1
TIMEOUT = 8
DONE = object()


def chat_chunk(text):
    choice = {
        "index": 0,
        "delta": {"content": text} if text is not None else {},
        "finish_reason": None if text is not None else "stop",
    }
    data = {"id": "chatcmpl-window", "object": "chat.completion.chunk", "model": "tiny",
            "choices": [choice]}
    return f"data: {json.dumps(data)}\n\n".encode()


@contextmanager
def provider():
    steps = Queue()
    posts = []
    finish = chat_chunk(None) + b"data: [DONE]\n\n"
    length = sum(len(chat_chunk(text)) for text in (FIRST, *PIECES, *TAIL)) + len(finish)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            posts.append(request)
            if len(posts) != 1:
                self.send_error(500)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(length))
            self.end_headers()
            while True:
                text = steps.get(timeout=TIMEOUT * 3)
                self.wfile.write(finish if text is None else chat_chunk(text))
                self.wfile.flush()
                if text is None:
                    return

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", steps, posts
        finally:
            steps.put(None)
            server.shutdown()
            thread.join(TIMEOUT)


@contextmanager
def request(web, path, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", web.port, timeout=TIMEOUT)
    try:
        headers = {"Accept": "text/event-stream, application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        conn.request("GET" if body is None else "POST", MOUNT + path, body, headers)
        with conn.getresponse() as response:
            yield response
    finally:
        conn.close()


def get_json(web, path, status=200):
    with request(web, path) as response:
        assert response.status == status, (path, response.status, status)
        assert response.getheader("Content-Type", "").startswith("application/json")
        return json.load(response)


def read_frame(response):
    fields = {}
    while True:
        line = response.readline()
        if not line:
            assert not fields, fields
            return None
        line = line.rstrip(b"\r\n")
        if line == b"":
            if not fields:
                continue
            if fields == {b"data": b"[DONE]"}:
                return DONE
            payload = json.loads(fields[b"data"])
            assert int(fields[b"id"]) == payload["sequence_number"], fields
            assert fields[b"event"].decode() == payload["type"], fields
            assert payload["run_epoch"] == 1, payload
            return payload
        if not line.startswith(b":"):
            key, sep, value = line.partition(b":")
            assert sep and key not in fields, line
            fields[key] = value.removeprefix(b" ")


def acknowledge(response, text, frames):
    # Acknowledge a piece on the downstream stream before allowing the next
    # upstream write. Network/curl coalescing cannot shrink the event count.
    observed = ""
    while observed != text:
        frame = read_frame(response)
        assert isinstance(frame, dict), "stream ended before the next piece was acknowledged"
        frames.append(frame)
        if frame["type"] == "response.output_text.delta":
            assert frame["delta"], frame
            observed += frame["delta"]
            assert text.startswith(observed), (text, observed)


def through_eof(response):
    frames = []
    while (frame := read_frame(response)) is not DONE:
        assert frame is not None, "stream ended without [DONE]"
        frames.append(frame)
    assert read_frame(response) is None, "[DONE] must be the only terminal delimiter"
    return frames


def assert_stream(response, through, status):
    assert response.status == 200, response.status
    assert response.getheader("Content-Type", "").startswith("text/event-stream")
    assert response.getheader("X-Term-LLM-Replay-Through") == str(through)
    assert response.getheader("X-Term-LLM-Response-Status") == status


def checkpoint(web, path, rid, text, status):
    state = get_json(web, path)
    assert state["id"] == rid and state["status"] == status, state
    recovery = state["recovery"]
    assert state["last_sequence_number"] == recovery["sequence_number"], state
    assistant = [message for message in recovery["messages"] if message["role"] == "assistant"]
    assert [message["content"] for message in assistant] == [text], assistant
    return recovery["min_replay_after"], recovery["sequence_number"]


def exercise(web, steps, posts):
    body = json.dumps({"stream": True, "agent": "", "input": "Fill the cursor window"})
    # Let the first token arrive even if headers are flushed with the first event.
    steps.put(FIRST)
    with ExitStack() as streams:
        original = streams.enter_context(request(web, "/v1/responses", body))
        assert original.status == 200, original.status
        rid = original.getheader("X-Response-ID")
        assert rid, original.getheaders()
        path = f"/v1/responses/{rid}"
        events = path + "/events?after="
        frames = []
        acknowledge(original, FIRST, frames)
        for cursor in ("abc", "1.5", "-1", "1&after=1", str(MAX_CURSOR + 1)):
            get_json(web, events + cursor, 400)

        for piece in PIECES:
            steps.put(piece)
            acknowledge(original, piece, frames)
        partial = FIRST + "".join(PIECES)
        floor, latest = checkpoint(web, path, rid, partial, "in_progress")
        assert latest == frames[-1]["sequence_number"], (latest, frames[-1])
        assert 0 < floor and latest - floor == WINDOW, (floor, latest)
        conflict = get_json(web, events + str(floor - 1), 409)
        assert conflict["snapshot_required"] is True, conflict
        assert conflict["min_replay_after"] == floor, conflict
        assert conflict["error"]["type"] == "conflict_error", conflict

        suffix = streams.enter_context(request(web, events + str(floor)))
        assert_stream(suffix, latest, "in_progress")
        replayed = [frame for frame in frames if frame["sequence_number"] > floor]
        assert len(replayed) == WINDOW, len(replayed)
        assert [read_frame(suffix) for _ in replayed] == replayed

        # Attach before publishing any of the new frames, and put the cursor one
        # frame past the replay seam: it must omit that frame but deliver later ones.
        future = latest + 1
        ahead = streams.enter_context(request(web, events + str(future)))
        assert_stream(ahead, future, "in_progress")
        before_live = len(frames)
        for piece in TAIL:
            steps.put(piece)
            acknowledge(original, piece, frames)
        steps.put(None)
        frames.extend(through_eof(original))
        live = frames[before_live:]
        assert live[0]["sequence_number"] == future, live
        assert live[-1]["type"] == "response.completed", live
        assert through_eof(suffix) == live
        assert through_eof(ahead) == live[1:]

    checkpoint(web, path, rid, partial + "".join(TAIL), "completed")
    with request(web, events + str(MAX_CURSOR)) as terminal:
        assert_stream(terminal, MAX_CURSOR, "completed")
        assert through_eof(terminal) == []
    assert len(posts) == 1, len(posts)


def check(binary):
    with provider() as (base_url, steps, posts):
        web = Web(binary, "--base-path", MOUNT, base_url=base_url)
        for name in ("DATA", "STATE", "CACHE"):
            web.env[f"XDG_{name}_HOME"] = str(web.home / name.lower())
        web.env["TMPDIR"] = str(web.home)
        with web:
            exercise(web, steps, posts)


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: compacted replay window, strict cursors, snapshot, and terminal EOF")

#!/usr/bin/env python3
"""Exercise independent body, decoded prompt, and completion limits on loopback."""

import json
import sys
import threading
from pathlib import Path

from completions_fixture import Scenario

PATH = "/audit/v1/chat/completions"
HTTP_BODY_LIMIT = 256 * 1024
PROMPT_LIMIT = 128 * 1024
OUTPUT_LIMIT = 256 * 1024
JSON_HEADERS = {"Content-Type": "application/json"}


def prompt(text, *, system=None, stream=False):
    messages = [] if system is None else [{"role": "system", "content": system}]
    return {"stream": stream, "messages": messages + [{"role": "user", "content": text}]}


def encode(payload):
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def chunk(text=None):
    choice = {"index": 0, "delta": {}, "finish_reason": "stop"}
    if text is not None:
        choice.update(delta={"content": text}, finish_reason=None)
    return b"data: " + encode({
        "id": "upstream-limit-fixture", "created": 1,
        "object": "chat.completion.chunk", "model": "tiny", "choices": [choice],
    }) + b"\n\n"


def output_fixture(release):
    # Valid, explicitly terminated upstream SSE. Spread over-limit output across
    # small frames so the test targets aggregate output rather than frame size.
    first = chunk("first")
    finish = chunk() + b"data: [DONE]\n\n"
    overflow = chunk("x" * 8192) * (OUTPUT_LIMIT // 8192)

    def respond(handler, request):
        text = request["messages"][-1]["content"]
        gated = text == "overflow-stream"
        tail = (overflow if gated or text == "overflow-json" else b"") + finish
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Content-Length", str(len(first) + len(tail)))
        handler.end_headers()
        try:
            handler.wfile.write(first)
            handler.wfile.flush()
            if gated and not release.wait(5):
                return
            handler.wfile.write(tail)
        except (BrokenPipeError, ConnectionResetError):
            # The API may close the upstream as soon as the limit is crossed.
            pass

    return respond


def assert_error(body, kind):
    payload = json.loads(body)
    assert payload["error"]["type"] == kind, payload
    assert "choices" not in payload, "error advertises a successful completion"
    assert b"[DONE]" not in body, "error advertises a successful stream"


def check_input(fixture):
    short = encode(prompt("tiny input"))
    # Valid JSON with tiny decoded content: only the HTTP body is too large.
    padded = short.ljust(HTTP_BODY_LIMIT + 1, b" ")
    status, _, _ = fixture.request("POST", PATH, padded, JSON_HEADERS)
    assert status == 413, status
    assert not fixture.posts, "HTTP body overflow reached upstream"

    # Each message is well within bounds; their combined UTF-8 byte length is
    # one byte too long, even though the HTTP body is safely below its limit.
    system = "a" * (PROMPT_LIMIT // 2)
    user = "é" * (PROMPT_LIMIT // 4)
    over = encode(prompt(user + "!", system=system))
    assert len(over) < HTTP_BODY_LIMIT
    status, _, body = fixture.request("POST", PATH, over, JSON_HEADERS)
    assert status == 400, (status, body[:200])
    assert_error(body, "invalid_request_error")
    assert not fixture.posts, "decoded prompt overflow reached upstream"

    too_many = {"messages": [{"role": "user", "content": "x"}] * 65}
    status, _, body = fixture.request("POST", PATH, too_many)
    assert status == 400, (status, body[:200])
    assert_error(body, "invalid_request_error")
    assert not fixture.posts, "message count overflow reached upstream"

    status, _, body = fixture.request("POST", PATH, encode(prompt(user, system=system)), JSON_HEADERS)
    assert status == 200, (status, body[:200])
    assert json.loads(body)["choices"][0]["message"]["content"] == "first"
    assert len(fixture.posts) == 1, "exact decoded limit should reach upstream once"


def check_output(fixture, release):
    status, _, body = fixture.request("POST", PATH, prompt("overflow-json"))
    assert status == 502, (status, body[:200])
    assert_error(body, "server_error")
    assert len(fixture.posts) == 2, "nonstreaming overflow should not retry"

    conn, response = fixture.open("POST", PATH, prompt("overflow-stream", stream=True))
    try:
        assert response.status == 200, response.status
        assert response.getheader("Content-Type", "").startswith("text/event-stream")
        first = response.readline(4096)
        assert first.startswith(b"data: "), first
        choice = json.loads(first[6:])["choices"][0]
        assert choice["delta"]["content"] == "first" and choice.get("finish_reason") is None
        assert response.readline(4096) == b"\n"
        release.set()
        tail = response.read(2 * OUTPUT_LIMIT)
    finally:
        release.set()
        response.close()
        conn.close()

    assert len(tail) < 2 * OUTPUT_LIMIT, "oversize output was not bounded"
    assert b"[DONE]" not in tail, "over-limit stream sent [DONE]"
    assert tail.endswith(b"\n\n"), "missing terminal SSE record"
    delivered = len("first")
    records = tail[:-2].split(b"\n\n")
    for record in records[:-1]:
        assert record.startswith(b"data: "), record[:100]
        choice = json.loads(record[6:])["choices"][0]
        assert choice.get("finish_reason") is None, "over-limit stream reported a finish"
        delivered += len(choice["delta"]["content"].encode("utf-8"))
    assert records[-1].startswith(b"data: "), records[-1][:100]
    assert_error(records[-1][6:], "server_error")
    assert delivered <= OUTPUT_LIMIT, delivered
    assert len(fixture.posts) == 3, "streaming overflow should not retry"


def main(binary):
    release = threading.Event()
    with Scenario(binary, respond=output_fixture(release)) as fixture:
        check_input(fixture)
        check_output(fixture, release)


if __name__ == "__main__":
    assert len(sys.argv) == 2 and Path(sys.argv[1]).is_absolute(), "expected one absolute executable path"
    main(sys.argv[1])

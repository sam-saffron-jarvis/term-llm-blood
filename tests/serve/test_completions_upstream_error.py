#!/usr/bin/env python3
"""Run with python3 -B tests/serve/test_completions_upstream_error.py /absolute/path/to/term-llm."""

import json
from pathlib import Path
import sys

from completions_fixture import Scenario


COMPLETIONS = "/audit/v1/chat/completions"
HEALTH = "/audit/healthz"
PROMPT = "a49-synthetic-private-prompt"
DIAGNOSTIC = "Bearer a49-fake-upstream-token at /a49-fixture/private/config.yaml"
PARTIAL = "Visible text before upstream truncation."


def send(handler, status, content_type, body):
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)
    handler.wfile.flush()


def reject(handler, _body):
    diagnostic = json.dumps({"error": {"message": DIAGNOSTIC}}).encode("utf-8")
    send(handler, 401, "application/json", diagnostic)


def truncate(handler, _body):
    text = {
        "id": "chatcmpl-fixture", "object": "chat.completion.chunk",
        "created": 1, "model": "tiny",
        "choices": [{"index": 0, "delta": {"role": "assistant", "content": PARTIAL},
                     "finish_reason": None}],
    }
    # Complete HTTP framing, but end the SSE stream inside a record without
    # an upstream finish reason or [DONE]. A clean HTTP EOF is not a clean stop.
    body = f'data: {json.dumps(text)}\n\ndata: {{"error": "{DIAGNOSTIC}'.encode("utf-8")
    send(handler, 200, "text/event-stream", body)


def post(scenario, stream):
    return scenario.request("POST", COMPLETIONS, {
        "model": "tiny",
        "stream": stream,
        "messages": [{"role": "user", "content": PROMPT}],
    })


def media_type(headers):
    return headers.get("content-type", "").partition(";")[0].strip().lower()


def check_error(envelope, scenario):
    assert isinstance(envelope, dict) and set(envelope) == {"error"}, "expected only an error"
    error = envelope["error"]
    assert isinstance(error, dict) and error.get("type") == "server_error", "wrong error type"
    assert isinstance(error.get("message"), str) and error["message"].strip(), "missing error message"
    # Check the decoded envelope too: JSON escaping must not hide a leak.
    decoded = repr(error)
    for private in (PROMPT, "a49-fake-upstream-token", "/a49-fixture/private/",
                    "127.0.0.1:", str(scenario.root)):
        assert private not in decoded, "private data in error envelope"


def check_ready_and_no_retry(scenario, calls):
    status, _, body = scenario.request("GET", HEALTH)
    assert status == 200 and json.loads(body) == {"status": "ok"}, "health after failure"
    assert len(scenario.posts) == calls, ("wrong upstream POST count", len(scenario.posts), calls)


def check_before_text(executable):
    with Scenario(executable, respond=reject) as scenario:
        # Even a streaming client must get ordinary JSON until any text is sent.
        for calls, stream in enumerate((False, True), 1):
            status, headers, body = post(scenario, stream)
            assert status == 502, ("expected bad gateway before text", stream, status)
            assert media_type(headers) == "application/json", "expected a JSON error"
            check_error(json.loads(body), scenario)
            check_ready_and_no_retry(scenario, calls)


def check_after_text(executable):
    with Scenario(executable, respond=truncate) as scenario:
        status, headers, body = post(scenario, True)
        assert status == 200, ("expected SSE to start before truncation", status)
        assert media_type(headers) == "text/event-stream", "expected SSE after text"
        assert b"[DONE]" not in body, "truncated upstream falsely signaled success"
        assert b"a49-fake-upstream-token" not in body, "upstream diagnostic leaked in SSE"
        frames = body.replace(b"\r\n", b"\n").split(b"\n\n")
        assert len(frames) >= 3 and frames[-1] == b"", "missing or incomplete terminal frame"
        events = []
        for frame in frames[:-1]:
            assert frame.startswith(b"data: "), "expected a framed SSE data event"
            events.append(json.loads(frame[len(b"data: "):]))
        check_error(events[-1], scenario)
        content = []
        for event in events[:-1]:
            assert event.get("object") == "chat.completion.chunk", "unexpected event before terminal error"
            for choice in event["choices"]:
                assert choice.get("finish_reason") is None, "unexpected finish before terminal error"
                content.append(choice["delta"].get("content", ""))
        assert "".join(content) == PARTIAL, "expected only the upstream text before truncation"
        check_ready_and_no_retry(scenario, 1)


def check_nontext(executable):
    for frame in (
        b'event: error\n\n',
        b'data: {"choices":[{"delta":{"content":"not visible","refusal":"refused"}}]}\n\n',
        b'data: {"choices":[{"delta":{"content":"not visible","tool_calls":{}}}]}\n\n',
        b'data: {"choices":[{"delta":{"content":"not visible","function_call":{"name":"not-a-tool"}}}]}\n\n',
    ):
        def respond(handler, _body):
            send(handler, 200, "text/event-stream", frame +
                 b'data: {"choices":[{"delta":{"content":"not visible"},"finish_reason":"stop"}]}\n\n'
                 b'data: [DONE]\n\n')

        with Scenario(executable, respond=respond) as scenario:
            for calls, stream in enumerate((False, True), 1):
                status, headers, body = post(scenario, stream)
                assert status == 502 and media_type(headers) == "application/json", (status, headers)
                assert b"not visible" not in body, "unsupported upstream event leaked text"
                check_error(json.loads(body), scenario)
                check_ready_and_no_retry(scenario, calls)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(__doc__)
    check_before_text(sys.argv[1])
    check_after_text(sys.argv[1])
    check_nontext(sys.argv[1])
    print("OK: upstream failures are redacted, not retried, and leave the API healthy")

#!/usr/bin/env python3
"""Run: python3 -B tests/opencode/test_messages_wire_malformed.py /absolute/path/to/term-llm."""

import json
import sys

from opencode_fixture import OC, msg


MODEL = "opencode-go:qwen4-max-low"
MARKER = "fixture-private-a15-anthropic-error"
TEXT = "Hello from Messages."


def check(binary, name, events, succeeds=False):
    # Use raw SSE so EOF, not a fixture-added [DONE], terminates each stream.
    wire = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"
                   for event in events).encode("utf-8")
    with OC(binary) as f:
        f.turns = [(200, "text/event-stream", wire)]
        result = f.run("ask", "--text", "--no-spinner", "-p", MODEL, "hello")
        requests = [(r["method"], r["path"]) for r in f.requests]
        assert requests == [
            ("GET", "/_proxy/client/v2/providers"),
            ("POST", "/fixture/oc/messages/v1/messages"),
        ], (name, requests)
        assert not f.turns, (name, "scripted response was not served")
        if succeeds:
            assert result.returncode == 0, (name, result.stderr)
            assert result.stdout.strip() == TEXT, (name, result.stdout)
        else:
            assert result.returncode > 0, (name, result.returncode)
            assert MARKER not in result.stdout, (name, "error leaked to stdout")
            assert MARKER not in result.stderr, (name, "error leaked to stderr")


if __name__ == "__main__":
    binary = sys.argv[1]
    complete = msg(TEXT)
    assert complete[-1]["type"] == "message_stop"
    check(binary, "EOF before message_stop", complete[:-1])
    check(binary, "Anthropic error event", [{
        "type": "error", "error": {"type": "overloaded_error", "message": MARKER},
    }])
    check(binary, "completed Messages control", complete, succeeds=True)
    print("OK: malformed Messages streams fail once without exposing provider errors; control succeeds")

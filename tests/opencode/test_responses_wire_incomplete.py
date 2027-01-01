#!/usr/bin/env python3
"""Run: python3 -B tests/opencode/test_responses_wire_incomplete.py /absolute/path/to/term-llm."""

import sys

from opencode_fixture import OC, resp


MODEL = "opencode-go:gpt-6-luna-low"
RESPONSES = "/fixture/oc/responses"
DELTA = b'data: {"type":"response.output_text.delta","delta":"partial"}\n\n'
INCOMPLETE = (
    DELTA
    + b'data: {"type":"response.incomplete","response":{"id":"resp_incomplete",'
    b'"status":"incomplete","incomplete_details":{"reason":"max_output_tokens"},'
    b'"output":[]}}\n\n'
)


def check(binary, name, turn, success):
    with OC(binary) as f:
        f.turns = [turn]
        result = f.run(
            "ask", "--text", "--no-spinner", "-p", MODEL, "hello",
        )
        assert not f.turns, (name, "scripted response was not served")
        requests = [(request["method"], request["path"]) for request in f.requests]
        assert [post["path"] for post in f.posts] == [RESPONSES], (name, requests)
        assert not any("chat/completions" in path for _, path in requests), (name, requests)
        if success:
            assert result.returncode == 0, (
                name, result.returncode, result.stdout, result.stderr,
            )
            assert result.stdout.strip() == "hello", (name, result.stdout)
        else:
            assert result.returncode != 0, (
                name, result.returncode, result.stdout, result.stderr,
            )


if __name__ == "__main__":
    binary = sys.argv[1]
    check(binary, "truncated SSE without response.completed",
          (200, "text/event-stream", DELTA), False)
    check(binary, "response.incomplete",
          (200, "text/event-stream", INCOMPLETE), False)
    check(binary, "completed control", resp("hello"), True)
    print("OK: incomplete Responses streams fail without POST fallback; control succeeds")

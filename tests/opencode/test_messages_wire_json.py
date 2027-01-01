#!/usr/bin/env python3
"""Run: python3 -B tests/opencode/test_messages_wire_json.py /absolute/path/to/term-llm."""

import json
import sys

from opencode_fixture import OC, msg


if __name__ == "__main__":
    parts = ('The "whole" answer.\n', 'Second line: café.')
    answer = "".join(parts)
    message = {
        "type": "message",
        "id": "msg_a15_json",
        "role": "assistant",
        "model": "qwen4-max",
        "content": [{"type": "text", "text": part} for part in parts],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 17, "output_tokens": 3},
    }
    with OC(sys.argv[1]) as f:
        f.turns = [(200, "application/json", json.dumps(message).encode("utf-8")), msg(answer)]
        args = ("ask", "--text", "--no-spinner", "-p", "opencode-go:qwen4-max-low", "hello")
        whole, streamed = f.run(*args), f.run(*args)
        for label, result in (("JSON", whole), ("SSE", streamed)):
            assert result.returncode == 0, (label, result.returncode, result.stdout, result.stderr)
        assert [post["path"] for post in f.posts] == ["/fixture/oc/messages/v1/messages"] * 2, f.requests
        assert whole.stdout == streamed.stdout, (whole.stdout, streamed.stdout)
        assert whole.stdout in (answer, answer + "\n"), whole.stdout
    print("OK: whole Messages JSON and SSE produce the same visible answer")

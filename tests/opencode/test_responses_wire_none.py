#!/usr/bin/env python3
"""Verify OpenCode Go gpt-6-luna reasoning selectors on native Responses.

Run: python3 -B tests/opencode/test_responses_wire_none.py /absolute/path/to/term-llm
"""

import sys
from pathlib import Path

from opencode_fixture import OC, resp

MODEL = "gpt-6-luna"
PATH = "/fixture/oc/responses"
REPLY = "synthetic gpt-6-luna reply"
CASES = [
    ("none", "none"),
    ("xhigh", "xhigh"),
    ("max", "max"),
    (None, None),
]


def check(binary):
    with OC(binary) as f:
        for suffix, effort in CASES:
            selector = MODEL if suffix is None else f"{MODEL}-{suffix}"
            f.turns = [resp(REPLY)]
            before = len(f.posts)
            result = f.run(
                "ask", "--text", "--no-spinner",
                "-p", f"opencode-go:{selector}", "hello",
            )
            assert result.returncode == 0, (
                selector, result.returncode, result.stdout, result.stderr,
            )
            assert result.stdout.strip() == REPLY, (selector, result.stdout, result.stderr)
            post, = f.posts[before:]
            assert post["path"] == PATH, (selector, post)
            body = post["body"]
            assert body.get("model") == MODEL, (selector, body)
            assert body.get("store") is False, (selector, body)
            assert body.get("stream") is True, (selector, body)
            assert body.get("include") == ["reasoning.encrypted_content"], (selector, body)
            if effort is None:
                assert "reasoning" not in body, (selector, body)
            else:
                assert body.get("reasoning") == {
                    "effort": effort,
                    "summary": "auto",
                }, (selector, body)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]))
    print("OK: gpt-6-luna plain omits reasoning and none/xhigh/max set Responses effort")

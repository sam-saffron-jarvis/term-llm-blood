#!/usr/bin/env python3
"""A14 Responses payload: developer system prompt and quoted Unicode user text.

Run with python3 -B tests/opencode/test_responses_wire_payload.py /absolute/path/to/term-llm.
"""

import sys
from pathlib import Path

from opencode_fixture import OC, resp


MODEL = "gpt-6-luna-low"
SYSTEM = 'System "A14" 雪: keep JSON {braces} and quotes.'
PROMPT = '{"note": "say \\"hi\\""} and literal "quotes" — café 雪 🚀'
REPLY = 'UTF-8 reply: café 雪 🚀 "quoted"'
PATH = "/fixture/oc/responses"


def check(binary):
    with OC(binary) as f:
        f.turns = [resp(REPLY)]
        result = f.run(
            "ask", "--text", "--no-spinner",
            "-m", SYSTEM,
            "-p", f"opencode-go:{MODEL}",
            PROMPT,
        )
        assert result.returncode == 0, (
            result.returncode, result.stdout, result.stderr,
        )
        assert result.stdout.strip() == REPLY, (result.stdout, result.stderr)

        posts = [post for post in f.posts if post["path"] == PATH]
        assert len(f.posts) == 1 and len(posts) == 1, f.requests
        body = posts[0]["body"]
        assert body.get("model") == "gpt-6-luna" and body["reasoning"]["effort"] == "low", body
        assert body.get("stream") is True, body
        assert body.get("store") is False, body
        items = body.get("input")
        assert isinstance(items, list), body
        assert [(item.get("type"), item.get("role"), item.get("content"))
                for item in items] == [
            ("message", "developer", SYSTEM),
            ("message", "user", PROMPT),
        ], items
        for key in ("messages", "stream_options", "reasoning_effort"):
            assert key not in body, (key, body)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
    print("OK: Responses payload preserves developer system prompt and Unicode quoted user text")

#!/usr/bin/env python3
"""Full JSON /responses fallback matches streamed control without loss or duplicate.

Run: python3 -B tests/opencode/test_responses_wire_fallback.py /absolute/path/to/term-llm
"""

import json
from pathlib import Path
import sys

from opencode_fixture import OC, finished, resp


MODEL = "gpt-6-luna-low"
PROMPT = "hello"
PARTS = ("synthetic fallback ", "reply")
REPLY = "".join(PARTS)


def check(binary):
    output = [{
        "type": "message",
        "role": "assistant",
        "content": [{"type": "output_text", "text": part} for part in PARTS],
    }]
    raw = json.dumps(finished(output)["response"]).encode("utf-8")

    with OC(binary) as f:
        def ask():
            return f.run(
                "ask", "--text", "--no-spinner",
                "-p", f"opencode-go:{MODEL}", PROMPT,
            )

        f.turns = [resp(REPLY)]
        control = ask()
        f.turns = [(200, "application/json", raw)]
        fallback = ask()

        assert control.returncode == 0, (control.stdout, control.stderr)
        assert fallback.returncode == 0, (fallback.stdout, fallback.stderr)
        assert control.stdout.strip() == REPLY, control.stdout
        assert fallback.stdout == control.stdout, (fallback.stdout, control.stdout)
        assert fallback.stdout.count(REPLY) == 1, fallback.stdout
        assert len(f.posts) == 2, f.requests
        for post in f.posts:
            assert post["path"] == "/fixture/oc/responses", post
            assert post["body"].get("model") == "gpt-6-luna" and post["body"]["reasoning"]["effort"] == "low", post["body"]
            assert post["body"].get("stream") is True, post["body"]


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]))
    print("OK: full JSON /responses response matches streamed control without loss or duplicate")

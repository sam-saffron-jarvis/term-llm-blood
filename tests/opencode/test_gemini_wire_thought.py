#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_gemini_wire_thought.py /absolute/path/to/term-llm."""

import json
import sys

from opencode_fixture import OC, gcall, gem, gevent


def check(binary):
    thought = "private-thought-marker"
    signature = "c2lnbmF0dXJl"  # base64 for signature
    ident = "call_1"
    args = {"path": "x.txt", "start_line": 1, "end_line": 1}
    final = "Read complete."
    with OC(binary) as f:
        (f.root / "x.txt").write_text("Fixture line\n", encoding="utf-8")
        f.turns = [
            [gevent([{"thought": True, "text": thought, "thoughtSignature": signature}],
                    finish="")] + gcall("read_file", args, ident),
            gem(final),
        ]
        result = f.run("ask", "--porcelain", "--no-spinner", "--tools", "read_file",
                       "-p", "opencode-go:gemini-4-argon-low", "Read x.txt.")
        assert result.returncode == 0, (result.stdout, result.stderr)
        assert result.stdout == final + "\n\n", result.stdout
        assert thought not in result.stderr and signature not in result.stderr, result.stderr
        assert len(f.posts) == 2, f.requests
        assert all(thought not in json.dumps(post["body"]) for post in f.posts), f.posts

        parts = [(entry["role"], part) for entry in f.posts[1]["body"]["contents"]
                 for part in entry["parts"]]
        calls = [(role, part) for role, part in parts if "functionCall" in part]
        replies = [(role, part) for role, part in parts if "functionResponse" in part]
        assert calls == [("model", {"thoughtSignature": signature, "functionCall": {
            "id": ident, "name": "read_file", "args": args,
        }})], calls
        assert replies == [("user", {"thoughtSignature": signature, "functionResponse": {
            "id": ident, "name": "read_file", "response": {"output": "1: Fixture line"},
        }})], replies


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(sys.argv[1])
    print("OK: Gemini hides thought text and replays only its signature on the tool pair")

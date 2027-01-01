#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_gemini_wire_multi.py /absolute/path/to/term-llm."""

import sys

from opencode_fixture import OC, gcall, gem


def check(binary):
    prompt = "Read first.txt and then second.txt."
    final = "Finished both reads."
    reads = [
        ("call_first", "first.txt", "First fixture line"),
        ("call_second", "second.txt", "Second fixture line"),
    ]
    with OC(binary) as f:
        f.turns = []
        history = [{"role": "user", "parts": [{"text": prompt}]}]
        for ident, path, line in reads:
            (f.root / path).write_text(line + "\n", encoding="utf-8")
            args = {"path": path, "start_line": 1, "end_line": 1}
            f.turns.append(gcall("read_file", args, ident))
            history.extend([
                {"role": "model", "parts": [{"functionCall": {
                    "id": ident, "name": "read_file", "args": args,
                }}]},
                {"role": "user", "parts": [{"functionResponse": {
                    "id": ident, "name": "read_file", "response": {"output": "1: " + line},
                }}]},
            ])
        f.turns.append(gem(final))
        result = f.run(
            "ask", "--porcelain", "--no-spinner", "--tools", "read_file",
            "-p", "opencode-go:gemini-4-argon-low", prompt,
        )
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert result.stdout == final + "\n\n", result.stdout
        endpoint = "/fixture/oc/gemini/models/gemini-4-argon:streamGenerateContent?alt=sse"
        assert [post["path"] for post in f.posts] == [endpoint] * 3, f.requests
        for index, post in enumerate(f.posts):
            contents = post["body"]["contents"]
            assert contents == history[:1 + 2 * index], (index, contents)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(sys.argv[1])
    print("OK: Gemini replays each read_file call and its matching output exactly once per request")

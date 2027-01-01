#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_gemini_wire_parallel.py /absolute/path/to/term-llm."""

import sys

from opencode_fixture import OC, gem, gevent


def check(binary):
    # Reverse lexical ID and path order so sorting cannot pass as ordered replay.
    reads = [("call_z", {"path": "z.txt"}, "First fixture line"),
             ("call_a", {"path": "a.txt"}, "Second fixture line")]
    calls = [
        {"functionCall": {"id": ident, "name": "read_file", "args": args}}
        for ident, args, _ in reads
    ]
    responses = [
        {"functionResponse": {"id": ident, "name": "read_file",
                              "response": {"output": "1: " + line}}}
        for ident, _, line in reads
    ]
    with OC(binary) as f:
        for _, args, line in reads:
            (f.root / args["path"]).write_text(line, encoding="utf-8")
        final = "Finished both reads."
        f.turns = [[gevent(calls)], gem(final)]
        result = f.run("ask", "--porcelain", "--no-spinner", "--tools", "read_file",
                       "-p", "opencode-go:gemini-4-argon-low", "Read z.txt and a.txt.")
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert result.stdout == final + "\n\n", result.stdout
        path = "/fixture/oc/gemini/models/gemini-4-argon:streamGenerateContent?alt=sse"
        assert [post["path"] for post in f.posts] == [path, path], f.requests

        initial, replay = [post["body"]["contents"] for post in f.posts]
        assert replay == initial + [
            {"role": "model", "parts": calls},
            {"role": "user", "parts": responses},
        ], replay


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(sys.argv[1])
    print("OK: two Gemini tool calls replay in order with grouped user responses")

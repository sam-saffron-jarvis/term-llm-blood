#!/usr/bin/env python3
"""Run: python3 -B tests/opencode/test_gemini_wire_signature.py /absolute/path/to/term-llm."""

import base64
import json
import sys

from opencode_fixture import OC, gem, gevent


def check(binary, mode):
    reads = [
        ("call_z", "z.txt", "First fixture line", "a16-private-thought-z"),
        ("call_a", "a.txt", "Second fixture line", "a16-private-thought-a!"),
    ]
    calls, responses = [], []
    answer = "Finished both signed reads."
    with OC(binary) as f:
        private = [f.token]
        for ident, path, line, marker in reads:
            (f.root / path).write_text(line, encoding="utf-8")
            signature = base64.b64encode(marker.encode("ascii")).decode("ascii")
            private.extend((marker, signature))
            calls.append({"functionCall": {"id": ident, "name": "read_file", "args": {"path": path}},
                          "thoughtSignature": signature})
            responses.append({"functionResponse": {"id": ident, "name": "read_file",
                                                  "response": {"output": "1: " + line}},
                              "thoughtSignature": signature})
        f.turns = [[gevent(calls)], gem(answer)]
        result = f.run("ask", mode, "--no-spinner", "--tools", "read_file",
                       "-p", "opencode-go:gemini-4-argon-low", "Read z.txt and a.txt.")
        for channel in ("stdout", "stderr"):
            output = getattr(result, channel)
            assert not any(token in output for token in private), (mode, channel, "private token leaked")
        assert result.returncode == 0, (mode, result.returncode, result.stdout, result.stderr)
        assert answer in result.stdout, (mode, result.stdout)
        if mode == "--json":
            assert all(isinstance(json.loads(line), dict) for line in result.stdout.splitlines())

        path = "/fixture/oc/gemini/models/gemini-4-argon:streamGenerateContent?alt=sse"
        assert [post["path"] for post in f.posts] == [path, path], (mode, len(f.posts))
        initial, replay = [post["body"]["contents"] for post in f.posts]
        assert replay == initial + [{"role": "model", "parts": calls},
                                    {"role": "user", "parts": responses}], (mode, replay)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    for mode in ("--text", "--json"):
        check(sys.argv[1], mode)
    print("OK: Gemini replays both signatures on calls and results without exposing them")

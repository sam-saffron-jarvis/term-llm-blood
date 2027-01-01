#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_gemini_wire_idless.py /absolute/path/to/term-llm."""

import sys

from opencode_fixture import OC, gem, gevent


def check(binary):
    args = {"path": "notes.txt", "start_line": 1, "end_line": 1}
    name = "read_file"
    line = "content from the anonymous Gemini tool call"
    final = "Finished reading."
    with OC(binary) as f:
        (f.root / args["path"]).write_text(line + "\nnot requested\n", encoding="utf-8")
        f.turns = [[gevent([{"functionCall": {"name": name, "args": args}}])], gem(final)]
        result = f.run("ask", "--porcelain", "--no-spinner", "--tools", name,
                       "-p", "opencode-go:gemini-4-argon-low", "Read line 1 of notes.txt.")
        assert result.returncode == 0, (result.stdout, result.stderr)
        assert result.stdout == final + "\n\n", result.stdout
        assert len(f.posts) == 2, f.requests

        replay = [(turn["role"], part) for turn in f.posts[1]["body"]["contents"]
                  for part in turn["parts"] if "functionCall" in part or "functionResponse" in part]
        call_id = "call_gemini_0"  # First anonymous call in pv_gemini_events.c.
        assert replay == [
            ("model", {"functionCall": {"id": call_id, "name": name, "args": args}}),
            ("user", {"functionResponse": {"id": call_id, "name": name,
                                             "response": {"output": "1: " + line}}}),
        ], replay


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: native Gemini replays an anonymous call with its paired function response")

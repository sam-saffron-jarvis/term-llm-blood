#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_messages_wire_parallel.py /absolute/path/to/term-llm."""

import sys

from opencode_fixture import OC, mcall, msg


def check(binary):
    # Deliberately put IDs and paths in reverse lexical order.
    reads = [("toolu_z", {"path": "z.txt"}, "First fixture line"),
             ("toolu_a", {"path": "a.txt"}, "Second fixture line")]
    with OC(binary) as f:
        for _, args, line in reads:
            (f.root / args["path"]).write_text(line, encoding="utf-8")
        first, second = [mcall("read_file", args, ident) for ident, args, _ in reads]
        # Keep one message envelope and insert the second tool block before its stop.
        turn = [event for event in first if event["type"] == "message_start"]
        turn += [dict(event, index=index) for index, events in enumerate((first, second))
                 for event in events if event["type"].startswith("content_block_")]
        turn += [event for event in first if event["type"] in ("message_delta", "message_stop")]
        final = "Finished both reads."
        f.turns = [turn, msg(final)]
        result = f.run("ask", "--porcelain", "--no-spinner", "--tools", "read_file",
                       "-p", "opencode-go:qwen4-max-low", "Read z.txt and a.txt.")
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert result.stdout == final + "\n\n", result.stdout
        assert [post["path"] for post in f.posts] == ["/fixture/oc/messages/v1/messages"] * 2, f.requests

        initial, replay = [post["body"]["messages"] for post in f.posts]
        expected = [
            {"role": "assistant", "content": [
                {"type": "tool_use", "id": ident, "name": "read_file", "input": args}
                for ident, args, _ in reads
            ]},
            {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": ident, "content": "1: " + line}
                for ident, _, line in reads
            ]},
        ]
        assert replay == initial + expected, replay


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(sys.argv[1])
    print("OK: two Messages tool uses replay in order with grouped user results")

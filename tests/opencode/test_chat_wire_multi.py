#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_chat_wire_multi.py /absolute/path/to/term-llm."""

import json
import sys

from opencode_fixture import OC, answer, call


def check(binary):
    args = [
        {"path": "first.txt", "start_line": 1, "end_line": 1},
        {"path": "second.txt", "start_line": 1, "end_line": 1},
    ]
    call_ids = ["oc-read-first", "oc-read-second"]
    lines = ["fixture text from the first file", "fixture text from the second file"]
    reasoning = "synthetic reasoning marker for the first read only"
    final = "Finished both reads."

    with OC(binary) as f:
        for arg, line in zip(args, lines):
            (f.root / arg["path"]).write_text(line + "\n", encoding="utf-8")
        f.turns = [
            call("read_file", args[0], ident=call_ids[0], reasoning=reasoning),
            call("read_file", args[1], ident=call_ids[1], reasoning=""),
            answer(final),
        ]
        result = f.run(
            "ask", "--porcelain", "--no-spinner", "--tools", "read_file",
            "-p", "opencode-go:hy4-high", "Read first.txt, then second.txt.",
        )
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert result.stdout == final + "\n\n", result.stdout
        assert reasoning not in result.stdout and reasoning not in result.stderr, (
            result.stdout, result.stderr,
        )

        assert len(f.posts) == 3, f.requests
        session = f.posts[0]["headers"].get("x-opencode-session")
        assert session, f.posts[0]
        for round_index, post in enumerate(f.posts):
            assert post["path"] == "/fixture/oc/chat/completions", post
            assert post["headers"].get("x-opencode-session") == session, post
            body = post["body"]
            assert body.get("model") == "hy4", body
            assert body.get("reasoning_effort") == "high", body
            messages = body["messages"]
            replay = [m for m in messages if m["role"] in ("assistant", "tool")]
            assert [m["role"] for m in replay] == ["assistant", "tool"] * round_index, messages

            for i in range(round_index):
                assistant, tool_result = replay[2 * i:2 * i + 2]
                (tool_call,) = assistant["tool_calls"]
                assert tool_call["id"] == call_ids[i] and tool_call["type"] == "function", tool_call
                assert tool_call["function"]["name"] == "read_file", tool_call
                assert json.loads(tool_call["function"]["arguments"]) == args[i], tool_call
                assert tool_result["tool_call_id"] == call_ids[i], tool_result
                assert tool_result["content"] == "1: " + lines[i], tool_result

                assert "reasoning" not in assistant, assistant
                if i == 0:
                    assert assistant.get("reasoning_content") == reasoning, assistant
                    assert reasoning not in (assistant.get("content") or ""), assistant
                else:
                    assert "reasoning_content" not in assistant, assistant
                    assert reasoning not in json.dumps(assistant), assistant


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(sys.argv[1])
    print("OK: native hy4-high replays two read_file results without leaking reasoning")

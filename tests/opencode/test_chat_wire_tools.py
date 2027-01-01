#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_chat_wire_tools.py /absolute/path/to/term-llm."""

import json
import sys

from opencode_fixture import OC, answer, call


def check(binary):
    args = {"path": "notes.txt", "start_line": 1, "end_line": 1}
    call_id = "oc-glm-read-1"
    file_line = "actual content from the local fixture"
    final = "Finished reading."

    with OC(binary) as f:
        (f.root / args["path"]).write_text(file_line + "\n", encoding="utf-8")
        tool_turn = call("read_file", args, ident=call_id)
        # The shared helper includes an empty field by default. Simulate true omission.
        del tool_turn[0]["choices"][0]["delta"]["reasoning_content"]
        f.turns = [tool_turn, answer(final)]
        r = f.run(
            "ask", "--porcelain", "--no-spinner", "--tools", "read_file",
            "-p", "opencode-go:glm-5.4-high", "Read line 1 of notes.txt.",
        )
        assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
        assert r.stdout == final + "\n\n", r.stdout

        assert len(f.posts) == 2, f.requests
        first, followup = f.posts
        for post in f.posts:
            assert post["path"] == "/fixture/oc/chat/completions", post
            body = post["body"]
            assert body.get("model") == "glm-5.4", body
            assert body.get("reasoning_effort") == "high", body
            assert body.get("stream") is True, body
        session = first["headers"].get("x-opencode-session")
        assert session and followup["headers"].get("x-opencode-session") == session, f.posts

        messages = followup["body"]["messages"]
        assistant, result = messages[-2:]
        assert assistant["role"] == "assistant", messages
        assert "reasoning_content" not in assistant, assistant
        (tool_call,) = assistant["tool_calls"]
        assert tool_call["id"] == call_id and tool_call["type"] == "function", tool_call
        assert tool_call["function"]["name"] == "read_file", tool_call
        assert json.loads(tool_call["function"]["arguments"]) == args, tool_call
        assert result["role"] == "tool" and result["tool_call_id"] == call_id, result
        assert result["content"] == "1: " + file_line, result


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: native opencode-go GLM replays read_file without an empty reasoning field")

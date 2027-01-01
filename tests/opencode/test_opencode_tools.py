#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_opencode_tools.py /absolute/path/to/term-llm."""

import json
import sys

from opencode_fixture import OC, answer, call


def check(binary):
    args = {"path": "notes.txt", "start_line": 1, "end_line": 1}
    call_id = "oc-read-1"
    reasoning = "private reasoning marker: read the first line before replying"
    file_line = "actual content from the local fixture"
    final = "Finished reading."

    with OC(binary) as f:
        (f.root / args["path"]).write_text(file_line + "\n", encoding="utf-8")
        f.turns = [call("read_file", args, ident=call_id, reasoning=reasoning), answer(final)]
        r = f.run(
            "ask", "--porcelain", "--no-spinner", "--tools", "read_file",
            "-p", "opencode-go:deepseek-v4.1-flash-max", "Read line 1 of notes.txt.",
        )
        assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
        assert reasoning not in r.stdout and reasoning not in r.stderr, (r.stdout, r.stderr)
        assert r.stdout == final + "\n\n", r.stdout

        assert len(f.posts) == 2, f.requests
        first, followup = f.posts
        assert first["path"] == followup["path"] == "/fixture/oc/chat/completions", f.posts
        session = first["headers"].get("x-opencode-session")
        assert session and followup["headers"].get("x-opencode-session") == session, f.posts

        messages = followup["body"]["messages"]
        assistant, result = messages[-2:]
        assert assistant["role"] == "assistant", messages
        assert assistant["reasoning_content"] == reasoning, assistant
        assert reasoning not in (assistant.get("content") or ""), assistant
        (tool_call,) = assistant["tool_calls"]
        assert tool_call["id"] == call_id and tool_call["type"] == "function", tool_call
        assert tool_call["function"]["name"] == "read_file", tool_call
        assert json.loads(tool_call["function"]["arguments"]) == args, tool_call
        assert result["role"] == "tool" and result["tool_call_id"] == call_id, result
        assert result["content"] == "1: " + file_line, result


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: native opencode-go replays a real read_file result with private reasoning")

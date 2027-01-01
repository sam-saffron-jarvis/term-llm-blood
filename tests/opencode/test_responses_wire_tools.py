#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_responses_wire_tools.py /absolute/path/to/term-llm."""

import json
import sys

from opencode_fixture import OC, rcall, resp


def check(binary):
    args = {"path": "notes.txt", "start_line": 1, "end_line": 1}
    call_id = "oc-responses-read-1"
    line = "actual content from the local fixture"
    final = "Finished reading."

    with OC(binary) as f:
        (f.root / args["path"]).write_text(line + "\n", encoding="utf-8")
        f.turns = [rcall("read_file", args, ident=call_id), resp(final)]
        result = f.run(
            "ask", "--porcelain", "--no-spinner", "--tools", "read_file",
            "-p", "opencode-go:gpt-6-luna-low", "Read line 1 of notes.txt.",
        )
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert result.stdout == final + "\n\n", result.stdout

        assert len(f.posts) == 2, f.requests
        first, followup = (post["body"] for post in f.posts)
        for post in f.posts:
            assert post["path"] == "/fixture/oc/responses", post
            body = post["body"]
            assert sorted(tool["name"] for tool in body["tools"]) == ["manage_workspace", "read_file"]
            (tool,) = (t for t in body["tools"] if t["name"] == "read_file")
            assert tool["type"] == "function" and tool["name"] == "read_file", tool
            assert "function" not in tool, tool
            schema = tool["parameters"]
            assert isinstance(schema, dict) and schema.get("type") == "object", schema
            assert schema["properties"]["path"]["type"] == "string", schema
            assert isinstance(body.get("parallel_tool_calls"), bool), body
        assert followup["parallel_tool_calls"] is first["parallel_tool_calls"], f.posts

        replay = [item for item in followup["input"]
                  if item["type"] in ("function_call", "function_call_output")]
        assert len(replay) == 2 and followup["input"][-2:] == replay, followup["input"]
        call, output = replay
        assert call["type"] == "function_call" and call["call_id"] == call_id, call
        assert call["name"] == "read_file" and json.loads(call["arguments"]) == args, call
        assert output["type"] == "function_call_output" and output["call_id"] == call_id, output
        assert output["output"] == "1: " + line, output


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: native opencode-go Responses advertises workspace management and replays read_file")

#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_messages_wire_tools.py /absolute/path/to/term-llm."""

import json
import sys

from opencode_fixture import OC, mcall, msg


def check(binary):
    args = {"path": "notes.txt", "start_line": 1, "end_line": 1}
    call_id = "toolu_read"
    line = "actual content from the local fixture"
    final = "Finished reading."
    turn = mcall("read_file", args, call_id)
    (index,) = [i for i, event in enumerate(turn)
                if event.get("delta", {}).get("type") == "input_json_delta"]
    event = turn[index]
    raw = event["delta"]["partial_json"]
    split = raw.index(args["path"]) + 3  # Split inside the filename string.
    turn[index:index + 1] = [
        {**event, "delta": {**event["delta"], "partial_json": part}}
        for part in (raw[:split], raw[split:])
    ]

    with OC(binary) as f:
        (f.root / args["path"]).write_text(line + "\nnot requested\n", encoding="utf-8")
        f.turns = [turn, msg(final)]
        result = f.run("ask", "--porcelain", "--no-spinner", "--trace", "--tools", "read_file",
                       "-p", "opencode-go:qwen4-max-low", "Read line 1 of notes.txt.")
        assert result.returncode == 0, (result.stdout, result.stderr)
        assert result.stdout == final + "\n\n", result.stdout
        assert len(f.posts) == 2, f.requests
        for post in f.posts:
            workspace, tool = post["body"]["tools"]
            assert [workspace["name"], tool["name"]] == ["manage_workspace", "read_file"]
            for declaration in (workspace, tool):
                assert not {"type", "parameters", "function"} & declaration.keys(), declaration
            schema = tool["input_schema"]
            assert schema["type"] == "object" and schema["properties"]["path"]["type"] == "string", schema

        replay = [(message["role"], block) for message in f.posts[1]["body"]["messages"]
                  for block in message["content"] if block["type"] in ("tool_use", "tool_result")]
        assert replay == [
            ("assistant", {"type": "tool_use", "id": call_id, "name": "read_file", "input": args}),
            ("user", {"type": "tool_result", "tool_use_id": call_id, "content": "1: " + line}),
        ], replay

        events = [json.loads(raw_line) for raw_line in result.stderr.splitlines() if raw_line.strip()]
        assert [e["event"] for e in events] == ["tool_call", "tool_result"], events
        assert all(e["id"] == call_id and e["name"] == "read_file" for e in events), events
        assert json.loads(events[0]["arguments"]) == args, events
        assert not events[1]["is_error"] and events[1]["content"] == "1: " + line, events


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: native opencode-go Messages replays streamed read_file and traces it in order")

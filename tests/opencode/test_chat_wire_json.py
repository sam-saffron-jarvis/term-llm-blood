#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_chat_wire_json.py /absolute/path/to/term-llm."""

import json
from pathlib import Path
import sys

from opencode_fixture import OC, answer, call


MODEL = "kimi-k3.2-flash"
CALL_ID = "kimi-read-1"
ARGS = {"path": "café-雪.txt", "start_line": 1, "end_line": 1}
READ_REASONING = "PRIVATE_KIMI_READ_REASONING"
FINAL_REASONING = "PRIVATE_KIMI_FINAL_REASONING"
FILE_LINE = "local file evidence: 雪"
TEXT = ("Finished reading: ", "café 雪 🚀.")


def sse(events):
    data = "".join(f"data: {json.dumps(event, ensure_ascii=False)}\n\n" for event in events)
    return (200, "text/event-stream", (data + "data: [DONE]\n\n").encode("utf-8"))


def check(binary):
    first, finish = call("read_file", ARGS, ident=CALL_ID, reasoning=READ_REASONING)
    # Split inside the JSON path string; the continuation has only the index
    # and arguments, not the call ID or function name.
    arguments = json.dumps(ARGS, ensure_ascii=False)
    split = arguments.index("雪")
    first["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] = arguments[:split]
    continuation = {
        **first,
        "choices": [{
            "index": 0,
            "delta": {"tool_calls": [{"index": 0, "function": {"arguments": arguments[split:]}}]},
            "finish_reason": None,
        }],
    }
    text_first, stop = answer(TEXT[0])
    text_last = {**text_first, "choices": [{"index": 0, "delta": {"content": TEXT[1]}, "finish_reason": None}]}
    text_first["choices"][0]["delta"]["reasoning_content"] = FINAL_REASONING

    with OC(binary) as f:
        (f.root / ARGS["path"]).write_text(FILE_LINE + "\nnot requested\n", encoding="utf-8")
        f.turns = [sse([first, continuation, finish]), sse([text_first, text_last, stop])]
        result = f.run(
            "ask", "--json", "--text", "--no-spinner", "--tools", "read_file",
            "-p", f"opencode-go:{MODEL}", "Read line 1 of the fixture file.",
        )
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert [post["path"] for post in f.posts] == ["/fixture/oc/chat/completions"] * 2, f.requests
        assert all(post["body"]["model"] == MODEL for post in f.posts), f.posts

        messages = f.posts[1]["body"]["messages"]
        assistant = messages[-2]
        assert assistant["role"] == "assistant", messages
        (replayed,) = assistant["tool_calls"]
        assert replayed["id"] == CALL_ID and replayed["function"]["name"] == "read_file", replayed
        assert json.loads(replayed["function"]["arguments"]) == ARGS, replayed
        tool_results = [message for message in messages if message["role"] == "tool"]
        (tool_result,) = tool_results
        assert tool_result["tool_call_id"] == CALL_ID, tool_result
        assert tool_result["content"] == "1: " + FILE_LINE, tool_result

    assert result.stdout.endswith("\n"), result.stdout
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    types = [row["type"] for row in rows]
    assert types[:3] == ["session.started", "tool.started", "tool.completed"], rows
    assert types[-2:] == ["stats", "done"], rows
    assert types[3:-2] and all(kind == "text.delta" for kind in types[3:-2]), rows
    assert [row["seq"] for row in rows] == list(range(len(rows))), rows
    started, completed = rows[1:3]
    for event in (started, completed):
        assert event["call_id"] == CALL_ID and event["name"] == "read_file", event
    assert started["args"] == ARGS and completed["success"] is True, rows
    assert rows[-2]["tool_calls"] == 1, rows
    assert "".join(row["text"] for row in rows[3:-2]) == "".join(TEXT), rows
    for marker in (READ_REASONING, FINAL_REASONING):
        assert marker not in result.stdout and marker not in result.stderr, (result.stdout, result.stderr)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
    print("OK: Kimi ask --json assembles split SSE arguments and emits ordered tool and text events")

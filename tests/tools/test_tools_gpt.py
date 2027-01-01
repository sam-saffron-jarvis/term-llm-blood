#!/usr/bin/env python3
"""ChatGPT ask tool regression: --tools read_file,glob over the synthetic proxy.

Usage: python3 -B tests/tools/test_tools_gpt.py ./term-llm

Only a temporary HOME, loopback fixture, and synthetic local files are used.
The CLI runs ask non-interactively (no TTY), sends both local tool schemas on
the Responses wire, executes a synthetic read_file call, and replays the result
with the exact call_id before rendering the final answer.
"""

import json
import sys

from chatgpt_driver import GPT


PROMPT = "Read the synthetic probe file and answer."
CALL_ID = "call_lt_gpt_1"
ITEM_ID = "fc_lt_gpt_1"
MARKER = "GPT-REPLAY-731"


def tool_turn(arguments):
    item = {
        "type": "function_call",
        "id": ITEM_ID,
        "call_id": CALL_ID,
        "name": "read_file",
        "arguments": arguments,
        "status": "completed",
    }
    split = len(arguments) // 2
    return [
        {
            "type": "response.output_item.added",
            "output_index": 0,
            "item": {**item, "arguments": "", "status": "in_progress"},
        },
        *[
            {
                "type": "response.function_call_arguments.delta",
                "output_index": 0,
                "item_id": ITEM_ID,
                "delta": part,
            }
            for part in (arguments[:split], arguments[split:])
        ],
        {
            "type": "response.output_item.done",
            "output_index": 0,
            "item": item,
        },
        {
            "type": "response.completed",
            "response": {
                "id": "resp_lt_gpt_1",
                "status": "completed",
                "output": [item],
                "usage": {"input_tokens": 7, "output_tokens": 4, "total_tokens": 11},
            },
        },
    ]


def check_schemas(request):
    tools = request.get("tools", [])
    assert isinstance(tools, list), type(tools)
    by_name = {}
    for tool in tools:
        assert tool.get("type") == "function", tool
        name = tool.get("name")
        assert isinstance(name, str) and name, tool
        assert isinstance(tool.get("description"), str) and tool["description"].strip(), tool
        assert isinstance(tool.get("parameters"), dict), tool
        assert name not in by_name, tools
        by_name[name] = tool["parameters"]
    # Go adds manage_workspace whenever a path-capable tool is selected.
    assert sorted(by_name) == ["glob", "manage_workspace", "read_file"], sorted(by_name)

    read = by_name["read_file"]
    assert read.get("type") == "object", read
    assert read.get("required") == ["path"], read
    props = read.get("properties")
    assert isinstance(props, dict), read
    assert props.get("path", {}).get("type") == "string", read

    glob = by_name["glob"]
    assert glob.get("type") == "object", glob
    assert glob.get("required") == ["pattern"], glob
    props = glob.get("properties")
    assert isinstance(props, dict), glob
    assert props.get("pattern", {}).get("type") == "string", glob
    assert props.get("path", {}).get("type") == "string", glob


def result_items(request):
    return [item for item in request.get("input", [])
            if item.get("type") == "function_call_output"]


def check_schemas_sent():
    with GPT() as g:
        g.turns = ["HELLO-GPT"]
        g.gap = 0
        result = g.run("ask", "--tools", "read_file,glob", PROMPT, stdin=b"")
        diagnostics = result.stdout + result.stderr
        assert result.returncode == 0, (result.returncode, diagnostics[-900:])
        assert b"HELLO-GPT" in result.stdout, result.stdout[-900:]
        assert len(g.requests) == 1, ("expected one ChatGPT POST", g.requests)
        check_schemas(g.requests[0])


def check_tool_replay():
    arguments = json.dumps({"path": "probe.txt"})
    with GPT() as g:
        (g.root / "probe.txt").write_text("GPT-REPLAY-731\nalpha-line\n", encoding="utf-8")
        g.turns = [tool_turn(arguments), "Final OK"]
        g.gap = 0
        result = g.run("ask", "--tools", "read_file,glob", PROMPT, stdin=b"")
        diagnostics = result.stdout + result.stderr
        assert result.returncode == 0, (result.returncode, diagnostics[-900:])
        assert b"Final OK" in result.stdout, result.stdout[-900:]
        assert b"Allow read_file?" not in diagnostics, diagnostics[-900:]
        assert b"Allow glob?" not in diagnostics, diagnostics[-900:]
        assert len(g.requests) == 2, ("expected tool follow-up POST", g.requests)

        first, second = g.requests
        check_schemas(first)
        check_schemas(second)
        assert result_items(first) == [], first.get("input")
        assert [item for item in first.get("input", [])
                if item.get("type") == "function_call"] == [], first.get("input")

        items = second.get("input", [])
        calls = [item for item in items if item.get("type") == "function_call"]
        outputs = result_items(second)
        assert len(calls) == 1, items
        assert len(outputs) == 1, items
        call, replay = calls[0], outputs[0]
        assert call.get("name") == "read_file", call
        assert call.get("call_id") == CALL_ID, call
        assert json.loads(call.get("arguments")) == {"path": "probe.txt"}, call
        assert replay.get("call_id") == CALL_ID, replay
        assert isinstance(replay.get("output"), str), replay
        assert MARKER in replay["output"], replay
        assert call is items[-2] and replay is items[-1], items
        assert items[:-2] == first.get("input", []), (first.get("input"), items)


def check():
    check_schemas_sent()
    check_tool_replay()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(f"usage: {sys.argv[0]} ./term-llm")
    check()
    print("OK: ChatGPT ask sends read_file+glob schemas and replays call_id")

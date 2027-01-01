#!/usr/bin/env python3
"""Run with python3 -B tests/providers/test_chatgpt_exec.py ./term-llm."""

import json

from chatgpt_driver import GPT


NAME = "suggest_commands"
PROMPT = 'list "café" files'
MARKERS = ("exec-low.txt", "exec-best.txt", "exec-tied.txt")
# If executed accidentally, these commands can only write markers in the
# fixture's temporary cwd. The best command also checks byte preservation.
SUGGESTIONS = [
    {"command": f": > {MARKERS[0]}", "explanation": "Low score", "likelihood": 2},
    {
        "command": f"printf '%s'  'café' > {MARKERS[1]}",
        "explanation": "First highest score",
        "likelihood": 10,
    },
    {"command": f": > {MARKERS[2]}", "explanation": "Later tie", "likelihood": 10},
]

arguments = json.dumps({"suggestions": SUGGESTIONS}, ensure_ascii=False)
call = {
    "type": "function_call",
    "id": "fc_exec",
    "call_id": "call_exec",
    "name": NAME,
    "arguments": arguments,
    "status": "completed",
}
split = len(arguments) // 2
with GPT() as g:
    g.turns = [[
        {
            "type": "response.output_item.added",
            "output_index": 0,
            "item": dict(call, arguments="", status="in_progress"),
        },
        *[
            {
                "type": "response.function_call_arguments.delta",
                "output_index": 0,
                "item_id": call["id"],
                "delta": delta,
            }
            for delta in (arguments[:split], arguments[split:])
        ],
        {
            "type": "response.output_item.done",
            "output_index": 0,
            "item": call,
        },
        {
            "type": "response.completed",
            "response": {"id": "resp_exec", "status": "completed", "output": [call]},
        },
    ]]
    proc = g.run("exec", "--print-only", "-n", str(len(SUGGESTIONS)), PROMPT)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert proc.stdout == (SUGGESTIONS[1]["command"] + "\n").encode("utf-8"), proc.stdout
    for marker in MARKERS:
        assert not (g.root / marker).exists(), f"--print-only executed: {marker}"

    assert (g.gets, len(g.requests)) == (1, 1), (g.gets, len(g.requests))
    request, = g.requests
    assert request["model"] == "gpt-6.2-sol", request["model"]
    assert request["reasoning"]["effort"] == "medium", request["reasoning"]
    assert request["stream"] is True and request["store"] is False
    assert request["tool_choice"] == {"type": "function", "name": NAME}, request["tool_choice"]
    tool, = request["tools"]
    assert tool["type"] == "function" and tool["name"] == NAME, tool
    schema = tool["parameters"]
    assert schema["type"] == "object" and schema["additionalProperties"] is False, schema
    assert schema["required"] == ["suggestions"], schema
    assert set(schema["properties"]) == {"suggestions"}, schema
    array = schema["properties"]["suggestions"]
    assert array["type"] == "array", array
    assert array["minItems"] == array["maxItems"] == len(SUGGESTIONS), array
    item = array["items"]
    assert item["type"] == "object" and item["additionalProperties"] is False, item
    expected_fields = {"command": "string", "explanation": "string", "likelihood": "integer"}
    assert sorted(item["required"]) == sorted(expected_fields), item
    assert {name: prop["type"] for name, prop in item["properties"].items()} == expected_fields, item

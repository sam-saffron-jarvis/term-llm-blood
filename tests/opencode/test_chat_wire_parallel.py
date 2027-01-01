#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_chat_wire_parallel.py /absolute/path/to/term-llm."""

import json
import sys

from opencode_fixture import OC, answer, call


def check(binary):
    model = "kimi-k3"
    reasoning = "Read both fixture files before replying."
    final = "Finished reading both files."
    reads = {
        "oc-read-left": ({"path": "left.txt", "start_line": 1, "end_line": 1}, "Left fixture line"),
        "oc-read-right": ({"path": "right.txt", "start_line": 1, "end_line": 1}, "Right fixture line"),
    }

    with OC(binary) as f:
        f.catalog["data"].append({"id": model})
        parallel = None
        for index, (ident, (args, line)) in enumerate(reads.items()):
            (f.root / args["path"]).write_text(line + "\n", encoding="utf-8")
            turn = call("read_file", args, ident=ident, reasoning=reasoning)
            if parallel is None:
                parallel = turn
            else:
                tool_call = turn[0]["choices"][0]["delta"]["tool_calls"][0]
                tool_call["index"] = index
                parallel[0]["choices"][0]["delta"]["tool_calls"].append(tool_call)
        f.turns = [parallel, answer(final)]

        r = f.run(
            "ask", "--porcelain", "--no-spinner", "--tools", "read_file",
            "-p", f"opencode-go:{model}-max", "Read line 1 of left.txt and right.txt.",
        )
        assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
        assert r.stdout == final + "\n\n", r.stdout

        assert len(f.posts) == 2, f.requests
        first, followup = f.posts
        for post in (first, followup):
            assert post["path"] == "/fixture/oc/chat/completions", post
            assert post["body"]["model"] == model, post

        messages = followup["body"]["messages"]
        assistants = [msg for msg in messages if msg["role"] == "assistant"]
        results = [msg for msg in messages if msg["role"] == "tool"]
        assert len(assistants) == 1 and len(results) == len(reads), messages
        assistant = assistants[0]
        assert messages[-3:] == [assistant, *results], messages
        assert assistant["reasoning_content"] == reasoning, assistant

        tool_calls = assistant["tool_calls"]
        assert len(tool_calls) == len(reads), tool_calls
        assert {item["id"] for item in tool_calls} == reads.keys(), tool_calls
        for item in tool_calls:
            assert item["type"] == "function" and item["function"]["name"] == "read_file", item
            assert json.loads(item["function"]["arguments"]) == reads[item["id"]][0], item
        assert {msg["tool_call_id"]: msg["content"] for msg in results} == {
            ident: "1: " + line for ident, (_, line) in reads.items()
        }, results


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: native Kimi replays two read_file calls and results once with reasoning")

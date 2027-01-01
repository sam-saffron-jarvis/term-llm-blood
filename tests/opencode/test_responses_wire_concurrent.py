#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_responses_wire_concurrent.py /absolute/path/to/term-llm."""

import json
import sys

from opencode_fixture import OC, finished, rcall, resp


def check(binary):
    reads = {
        "call_left": ({"path": "left.txt", "start_line": 1, "end_line": 1}, "Left fixture line"),
        "call_right": ({"path": "right.txt", "start_line": 1, "end_line": 1}, "Right fixture line"),
    }
    final = "Finished reading both files."

    with OC(binary) as f:
        output = []
        for ident, (args, line) in reads.items():
            (f.root / args["path"]).write_text(line + "\n", encoding="utf-8")
            (event,) = rcall("read_file", args, ident=ident)
            output.extend(event["response"]["output"])
        f.turns = [[finished(output)], resp(final)]

        r = f.run(
            "ask", "--porcelain", "--no-spinner", "--tools", "read_file",
            "-p", "opencode-go:gpt-6-luna-low", "Read line 1 of left.txt and right.txt.",
        )
        assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
        assert r.stdout == final + "\n\n", r.stdout
        assert [post["path"] for post in f.posts] == ["/fixture/oc/responses"] * 2, f.requests

        items = f.posts[1]["body"]["input"]
        calls = [item for item in items if item["type"] == "function_call"]
        results = [item for item in items if item["type"] == "function_call_output"]
        assert len(calls) == len(results) == len(reads), items
        assert {item["call_id"]: (item["name"], json.loads(item["arguments"])) for item in calls} == {
            ident: ("read_file", args) for ident, (args, _) in reads.items()
        }, calls
        assert {item["call_id"]: item["output"] for item in results} == {
            ident: "1: " + line for ident, (_, line) in reads.items()
        }, results


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: native OpenCode Go Responses pairs both read_file results by call ID")

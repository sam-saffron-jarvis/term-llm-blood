#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_responses_wire_stream.py /absolute/path/to/term-llm."""

import json
import sys

from opencode_fixture import OC, finished, resp


ARGS = {"path": "notes.txt", "start_line": 2, "end_line": 2}
CALL_ID = "call_a14_read"
FILE_LINE = "Actual content from the Responses fixture."
PROMPT = "Read line 2 of notes.txt."
ANSWER = "Finished reading."


def tool_stream(with_snapshot):
    arguments = json.dumps(ARGS)
    item = dict(type="function_call", id="fc_a14_read", call_id=CALL_ID,
                name="read_file", status="completed")
    added = dict(type="response.output_item.added", output_index=0,
                 item={**item, "arguments": "", "status": "in_progress"})
    # Break inside the path, so neither of the first two deltas is standalone JSON.
    split = arguments.index("notes") + 2
    pieces = (arguments[:split], arguments[split:-1], arguments[-1:])
    deltas = [dict(type="response.function_call_arguments.delta", output_index=0,
                   item_id=item["id"], delta=piece) for piece in pieces]
    # Cover both snapshot replacement and the fallback that joins the fragments.
    if with_snapshot == "empty":
        item["arguments"] = ""
    elif with_snapshot:
        item["arguments"] = arguments
    done = dict(type="response.output_item.done", output_index=0, item=item)
    events = [added, *deltas, done, finished([item])]
    raw = "".join(f"event: {e['type']}\r\ndata: {json.dumps(e)}\r\n\r\n" for e in events)
    return 200, "text/event-stream", (raw + "data: [DONE]\r\n\r\n").encode("utf-8")


def check(binary, with_snapshot):
    with OC(binary) as f:
        (f.root / ARGS["path"]).write_text("Skip this line.\n" + FILE_LINE + "\n", encoding="utf-8")
        f.turns = [tool_stream(with_snapshot), resp(ANSWER)]
        result = f.run(
            "ask", "--json", "--text", "--no-spinner", "--tools", "read_file",
            "-p", "opencode-go:gpt-6-luna-low", PROMPT,
        )
        assert result.returncode == 0, (with_snapshot, result.stdout, result.stderr)
        assert [p["path"] for p in f.posts] == ["/fixture/oc/responses"] * 2, f.requests

        items = f.posts[1]["body"]["input"]
        assert items[-3] == dict(type="message", role="user", content=PROMPT), items
        call, output = items[-2:]
        assert [i for i in items if i["type"] in ("function_call", "function_call_output")] == [call, output], items
        assert call["type"] == "function_call" and call["call_id"] == CALL_ID, call
        assert call["name"] == "read_file" and json.loads(call["arguments"]) == ARGS, call
        assert output == dict(type="function_call_output", call_id=CALL_ID,
                              output="2: " + FILE_LINE), output

        rows = [json.loads(line) for line in result.stdout.splitlines()]
        started, completed = [row for row in rows if row["type"] in ("tool.started", "tool.completed")]
        assert started["type"] == "tool.started" and started["args"] == ARGS, started
        assert completed["type"] == "tool.completed" and completed["success"] is True, completed
        for event in (started, completed):
            assert event["call_id"] == CALL_ID and event["name"] == "read_file", event
        assert "".join(row["text"] for row in rows if row["type"] == "text.delta") == ANSWER, rows


if __name__ == "__main__":
    for with_snapshot in (False, True, "empty"):
        check(sys.argv[1], with_snapshot)
    print("OK: Responses SSE merges split arguments and executes and replays read_file once")

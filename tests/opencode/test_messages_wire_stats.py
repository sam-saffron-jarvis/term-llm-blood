#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_messages_wire_stats.py /absolute/path/to/term-llm."""

import json
import sys

from opencode_fixture import OC, msg


def check(binary):
    text = "雪とコーヒー ☕"
    thinking = "Synthetic private reasoning."
    events = msg(text)
    # Supply prompt usage at start and cumulative completion usage at the end.
    next(e for e in events if e["type"] == "message_start")["message"]["usage"] = {
        "input_tokens": 17, "output_tokens": 1,
    }
    next(e for e in events if e["type"] == "message_delta")["usage"] = {"output_tokens": 3}
    first_block = next(i for i, e in enumerate(events) if e["type"] == "content_block_start")
    for event in events[first_block:]:
        if "index" in event:
            event["index"] += 1
    events[first_block:first_block] = [
        {"type": "content_block_start", "index": 0,
         "content_block": {"type": "thinking", "thinking": ""}},
        {"type": "content_block_delta", "index": 0,
         "delta": {"type": "thinking_delta", "thinking": thinking}},
        {"type": "content_block_stop", "index": 0},
    ]

    with OC(binary) as f:
        f.turns = [events]
        result = f.run("ask", "--json", "--no-spinner", "-p",
                       "opencode-go:qwen3.7-plus-high", "Report the fixture statistics.")
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert [p["path"] for p in f.posts] == ["/fixture/oc/messages/v1/messages"], f.requests
        assert f.posts[0]["body"]["stream"] is True, f.posts

    rows = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    kinds = [row["type"] for row in rows]
    assert kinds[:1] == ["session.started"] and kinds[-2:] == ["stats", "done"], rows
    assert "error" not in kinds and kinds.count("stats") == 1, rows
    visible = "".join(row["text"] for row in rows if row["type"] == "text.delta")
    assert thinking not in visible and visible == text, visible
    stats = rows[-2]
    assert (stats["input_tokens"], stats["output_tokens"]) == (17, 3), stats
    assert rows[-1]["tokens"] == 3, rows[-1]


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: ask --json Messages streams UTF-8 once without thinking and reports usage")

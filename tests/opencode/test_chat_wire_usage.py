#!/usr/bin/env python3
"""OpenCode Go ask --json usage statistics from a trailing usage-only frame.

Run with python3 -B tests/opencode/test_chat_wire_usage.py /absolute/path/to/term-llm.

The fixture streams minimax-m4 content deltas, a finish chunk, and then a
final SSE frame with empty choices and token usage. The CLI must report the
exact input/output token statistics and the streamed answer text as JSONL.
"""

import json
from pathlib import Path
import sys

from opencode_fixture import OC


MODEL = "minimax-m4"
PROMPT = "Report the fixture usage."
PART1 = "minimax usage "
PART2 = "answer"
ANSWER = PART1 + PART2
USAGE_IN = 41
USAGE_OUT = 13
USAGE_TOTAL = USAGE_IN + USAGE_OUT


def chunk(delta, finish_reason=None):
    return {
        "id": "chatcmpl-a13-usage",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": MODEL,
        "choices": [{
            "index": 0,
            "delta": delta,
            "finish_reason": finish_reason,
        }],
    }


def usage_stream():
    return [
        chunk({"role": "assistant", "content": ""}),
        chunk({"content": PART1}),
        chunk({"content": PART2}),
        chunk({}, "stop"),
        {
            "id": "chatcmpl-a13-usage",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": MODEL,
            "choices": [],
            "usage": {
                "prompt_tokens": USAGE_IN,
                "completion_tokens": USAGE_OUT,
                "total_tokens": USAGE_TOTAL,
            },
        },
    ]


def check(binary):
    with OC(binary) as f:
        f.turns = [usage_stream()]
        result = f.run(
            "ask",
            "--json",
            "--no-spinner",
            "-p",
            f"opencode-go:{MODEL}",
            PROMPT,
        )

        assert result.returncode == 0, (
            result.returncode,
            result.stdout,
            result.stderr,
        )
        assert result.stdout.endswith("\n"), result.stdout
        assert len(f.posts) == 1, f.requests
        post = f.posts[0]
        assert post["path"] == "/fixture/oc/chat/completions", post["path"]
        body = post["body"]
        assert body.get("model") == MODEL, body
        assert body.get("stream") is True, body
        assert body.get("stream_options", {}).get("include_usage") is True, body

        rows = [
            json.loads(line)
            for line in result.stdout.splitlines()
            if line.strip()
        ]
        assert rows, result.stdout
        assert rows[0].get("type") == "session.started", rows
        assert [row.get("type") for row in rows[-2:]] == ["stats", "done"], rows
        assert not any(row.get("type") == "error" for row in rows), rows

        deltas = [
            row.get("text", "")
            for row in rows
            if row.get("type") == "text.delta"
        ]
        assert "".join(deltas) == ANSWER, (deltas, rows)

        stats_rows = [row for row in rows if row.get("type") == "stats"]
        assert len(stats_rows) == 1, rows
        stats = stats_rows[0]
        assert stats.get("input_tokens") == USAGE_IN, stats
        assert stats.get("output_tokens") == USAGE_OUT, stats
        assert stats.get("llm_calls") == 1, stats
        assert stats.get("tool_calls") == 0, stats
        assert rows[-1].get("tokens") == USAGE_OUT, rows[-1]


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
    print(
        "OK: ask --json minimax-m4 reports streamed text and trailing "
        "usage-only frame statistics"
    )

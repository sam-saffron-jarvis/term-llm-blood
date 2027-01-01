#!/usr/bin/env python3
"""OpenCode raw SSE fragment test: python3 -B tests/opencode/test_opencode_fragment.py /abs/term-llm.

A raw Chat Completions event-stream with several content deltas, hidden
reasoning, multibyte UTF-8, a finish chunk, and a usage-only final chunk must
produce JSONL text.delta events on stdout, exact usage statistics, and no
reasoning rendered as answer. The request must make exactly one POST.
"""

import json
from pathlib import Path
import sys

from opencode_fixture import OC


PART1 = "Multi-delta start: "
PART2 = "caf\u00e9 \u96ea \U0001F680\n"
PART3 = "end of fragment."
ANSWER = PART1 + PART2 + PART3
REASONING = "HIDDENFRAGMENTREASONING"
USAGE_IN = 23
USAGE_OUT = 9
USAGE_TOTAL = USAGE_IN + USAGE_OUT


def fragment_sse():
    def chunk(delta, finish_reason=None):
        return {
            "id": "chatcmpl-a12-fragment",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "deepseek-v4.1-flash",
            "choices": [{
                "index": 0,
                "delta": delta,
                "finish_reason": finish_reason,
            }],
        }

    events = [
        chunk({"role": "assistant", "content": ""}),
        chunk({"content": PART1}),
        chunk({"reasoning_content": REASONING}),
        chunk({"content": PART2}),
        chunk({"content": PART3}),
        chunk({}, "stop"),
        {
            "choices": [],
            "usage": {
                "prompt_tokens": USAGE_IN,
                "completion_tokens": USAGE_OUT,
                "total_tokens": USAGE_TOTAL,
            },
        },
    ]
    encoded = []
    for event in events:
        payload = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
        encoded.append(b"data: " + payload.encode("utf-8") + b"\n\n")
    encoded.append(b"data: [DONE]\n\n")
    return b"".join(encoded)


def check(binary):
    raw = fragment_sse()
    with OC(binary) as f:
        f.turns = [(200, "text/event-stream", raw)]
        result = f.run(
            "ask",
            "--json",
            "--no-spinner",
            "-p",
            "opencode-go:deepseek-v4.1-flash-max",
            "hello",
        )

        assert result.returncode == 0, (
            result.returncode,
            result.stdout,
            result.stderr,
        )
        assert len(f.posts) == 1, f.requests
        assert REASONING not in result.stdout, result.stdout
        assert REASONING not in result.stderr, result.stderr

        rows = [
            json.loads(line)
            for line in result.stdout.splitlines()
            if line.strip()
        ]
        assert rows, result.stdout
        assert rows[0].get("type") == "session.started", rows
        assert rows[-1].get("type") == "done", rows

        deltas = [
            row.get("text", "")
            for row in rows
            if row.get("type") == "text.delta"
        ]
        assert deltas, rows
        assert "".join(deltas) == ANSWER, (deltas, rows)
        for delta in deltas:
            assert REASONING not in delta, (delta, rows)

        stats_rows = [row for row in rows if row.get("type") == "stats"]
        assert len(stats_rows) == 1, rows
        stats = stats_rows[0]
        assert stats.get("input_tokens") == USAGE_IN, stats
        assert stats.get("output_tokens") == USAGE_OUT, stats
        assert stats.get("tool_calls") == 0, stats
        assert rows[-1].get("tokens") == USAGE_OUT, rows[-1]


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
    print(
        "OK: ask --json decodes raw multi-delta multibyte UTF-8 SSE and "
        "usage-only last chunk in one POST without rendering reasoning"
    )

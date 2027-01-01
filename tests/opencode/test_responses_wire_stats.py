#!/usr/bin/env python3
"""OpenCode Go Responses ask --json reports one delta and final stats.

Run with python3 -B tests/opencode/test_responses_wire_stats.py /absolute/path/to/term-llm.
"""

import json
from pathlib import Path
import sys

from opencode_fixture import OC, resp


MODEL = "gpt-6-luna-low"
PROMPT = "Report the fixture statistics."
TEXT = "Luna reports stats exactly once."


def check(binary):
    with OC(binary) as f:
        # resp repeats TEXT in both output_text.delta and completed.
        f.turns = [resp(TEXT)]
        result = f.run(
            "ask", "--json", "--no-spinner",
            "-p", f"opencode-go:{MODEL}", PROMPT,
        )
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert [post["path"] for post in f.posts] == ["/fixture/oc/responses"], f.requests

        assert result.stdout.endswith("\n"), result.stdout
        rows = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
        types = [row["type"] for row in rows]
        assert types and types[0] == "session.started", rows
        assert types[-3:] == ["usage", "stats", "done"], rows
        assert types[1:-3] and all(kind == "text.delta" for kind in types[1:-3]), rows
        assert (rows[-3]["input_tokens"], rows[-3]["output_tokens"]) == (17, 3), rows[-3]
        assert not any(kind == "error" for kind in types), rows
        assert [row["seq"] for row in rows] == list(range(len(rows))), rows

        deltas = [row["text"] for row in rows if row["type"] == "text.delta"]
        assert deltas == [TEXT], deltas
        assert "".join(deltas) == TEXT and result.stdout.count(TEXT) == 1, (deltas, result.stdout)

        stats_rows = [row for row in rows if row["type"] == "stats"]
        assert len(stats_rows) == 1, rows
        stats = stats_rows[0]
        assert stats["input_tokens"] == 17, stats
        assert stats["output_tokens"] == 3, stats
        assert stats["llm_calls"] == 1, stats
        assert stats["tool_calls"] == 0, stats
        assert rows[-1]["tokens"] == 3, rows[-1]


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    check(Path(sys.argv[1]).resolve(strict=True))
    print("OK: ask --json Responses single delta and completed reports text once with stats")

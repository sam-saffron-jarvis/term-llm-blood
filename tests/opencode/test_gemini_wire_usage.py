#!/usr/bin/env python3
"""Run: python3 -B tests/opencode/test_gemini_wire_usage.py /absolute/path/to/term-llm."""

import json
import sys

from opencode_fixture import OC, gevent


def check(binary):
    answer = "The visible answer."
    thought = "Synthetic private Gemini thought."
    prompt, candidates, thoughts = 17, 3, 7
    event = gevent([{"text": thought, "thought": True}, {"text": answer}])
    event["usageMetadata"] = {
        "promptTokenCount": prompt,
        "candidatesTokenCount": candidates,
        "thoughtsTokenCount": thoughts,
    }
    with OC(binary) as f:
        f.turns = [[event]]
        result = f.run("ask", "--json", "--no-spinner", "-p",
                       "opencode-go:gemini-4-argon-low", "Report fixture usage.")
        assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
        assert [p["path"] for p in f.posts] == [
            "/fixture/oc/gemini/models/gemini-4-argon:streamGenerateContent?alt=sse",
        ], f.requests

    assert thought not in result.stdout and thought not in result.stderr, result
    rows = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    visible = "".join(row["text"] for row in rows if row["type"] == "text.delta")
    assert visible == answer, rows
    stats = [row for row in rows if row["type"] == "stats"]
    assert len(stats) == 1, rows
    assert (stats[0]["input_tokens"], stats[0]["output_tokens"]) == (
        prompt, candidates + thoughts,
    ), stats


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: Gemini JSON usage counts thought tokens without exposing thought text")

#!/usr/bin/env python3
"""Run: python3 -B tests/opencode/test_gemini_wire_incomplete.py /absolute/path/to/term-llm."""

import json
import sys

from opencode_fixture import OC, gcall, gem, gevent


MODEL = "opencode-go:gemini-4-argon-low"
GEMINI = "/fixture/oc/gemini/models/gemini-4-argon:streamGenerateContent?alt=sse"
FINAL = "Fresh Gemini response."


def raw_sse(*events):
    data = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
    return 200, "text/event-stream", data.encode("utf-8")


def check(binary, name, turn, success=False):
    with OC(binary) as f:
        (f.root / "note.txt").write_text("Synthetic tool input.\n", encoding="utf-8")
        # If a pending call is dispatched or the request is retried, record its POST.
        f.turns = [turn] if success else [turn, gem("Unexpected follow-up.")]
        result = f.run("ask", "--text", "--no-spinner", "--tools", "read_file",
                       "-p", MODEL, "Read note.txt if needed.")
        assert [post["path"] for post in f.posts] == [GEMINI], (name, f.requests)
        assert len(f.turns) == (0 if success else 1), (name, f.requests)
        outcome = (name, result.returncode, result.stdout, result.stderr)
        if success:
            assert result.returncode == 0 and result.stdout.strip() == FINAL, outcome
        else:
            assert result.returncode > 0, outcome


if __name__ == "__main__":
    binary = sys.argv[1]
    pending, = gcall("read_file", {"path": "note.txt"})
    del pending["candidates"][0]["finishReason"]
    check(binary, "EOF without finishReason", raw_sse(pending))
    # A later STOP must not turn any of these failures into a tool round.
    stop = gevent([])
    check(binary, "provider error", raw_sse(pending, {"error": {
        "code": 503, "status": "UNAVAILABLE", "message": "Synthetic Gemini error",
    }}, stop))
    check(binary, "SAFETY finish", raw_sse(pending, gevent([], finish="SAFETY"), stop))
    check(binary, "SAFETY prompt block", raw_sse(pending, {
        "promptFeedback": {"blockReason": "SAFETY"},
    }, stop))
    check(binary, "fresh STOP control", gem(FINAL), success=True)
    print("OK: incomplete, errored and blocked Gemini streams fail without a tool follow-up; control succeeds")

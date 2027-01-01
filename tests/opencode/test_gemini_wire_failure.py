#!/usr/bin/env python3
"""Run: python3 -B tests/opencode/test_gemini_wire_failure.py /absolute/path/to/term-llm."""

import json
import sys

from opencode_fixture import OC, gcall, gem


GEMINI = "/fixture/oc/gemini/models/gemini-4-argon:streamGenerateContent?alt=sse"
ERROR_MARKER = "fixture-private-gemini-error-body"
FINAL = "Finished reading."


def check(binary, fail):
    args = {"path": "notes.txt", "start_line": 1, "end_line": 1}
    call_id = "call_read"
    line = "actual content from the Gemini fixture"
    with OC(binary) as f:
        (f.root / args["path"]).write_text(line + "\n", encoding="utf-8")
        if fail:
            body = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED",
                              "message": f"{ERROR_MARKER} {f.token}"}}
            followup = (429, "application/json", json.dumps(body).encode("utf-8"))
        else:
            followup = gem(FINAL)
        f.turns = [gcall("read_file", args, ident=call_id), followup]

        result = f.run("ask", "--porcelain", "--no-spinner", "--tools", "read_file",
                       "-p", "opencode-go:gemini-4-argon-low", "Read line 1 of notes.txt.")
        requests = [(r["method"], r["path"]) for r in f.requests]
        assert requests == [("GET", "/_proxy/client/v2/providers"),
                            ("POST", GEMINI), ("POST", GEMINI)], (fail, requests)
        assert not f.turns, (fail, "scripted response was not served")
        outputs = [part["functionResponse"] for message in f.posts[1]["body"]["contents"]
                   if message["role"] == "user" for part in message["parts"]
                   if "functionResponse" in part]
        assert outputs == [{"id": call_id, "name": "read_file",
                            "response": {"output": "1: " + line}}], outputs

        if fail:
            assert result.returncode > 0, result.returncode
            for stream, output in (("stdout", result.stdout), ("stderr", result.stderr)):
                assert ERROR_MARKER not in output, (stream, "response body leaked")
                assert f.token not in output, (stream, "proxy token leaked")
            assert "HTTP 429" in result.stderr, result.stderr
        else:
            assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
            assert result.stdout == FINAL + "\n\n", result.stdout


if __name__ == "__main__":
    check(sys.argv[1], fail=True)
    check(sys.argv[1], fail=False)
    print("OK: native Gemini HTTP 429 after read_file is redacted without retry or SDK replay; fresh control succeeds")

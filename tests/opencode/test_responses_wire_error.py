#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_responses_wire_error.py /absolute/path/to/term-llm."""

import json
import sys

from opencode_fixture import OC, rcall, resp


SELECTOR = "opencode-go:gpt-6-luna-low"
ERROR_MARKER = "fixture-private-responses-error-body"
FINAL = "Finished reading."


def check(binary, fail):
    args = {"path": "notes.txt", "start_line": 1, "end_line": 1}
    call_id = "call_read"
    file_line = "actual content from the Responses fixture"
    with OC(binary) as f:
        (f.root / args["path"]).write_text(file_line + "\n", encoding="utf-8")
        if fail:
            body = json.dumps({"error": {"message": f"{ERROR_MARKER} {f.token}"}})
            followup = (429, "application/json", body.encode("utf-8"))
        else:
            followup = resp(FINAL)
        f.turns = [rcall("read_file", args, ident=call_id), followup]

        result = f.run(
            "ask", "--porcelain", "--no-spinner", "--tools", "read_file",
            "-p", SELECTOR, "Read line 1 of notes.txt.",
        )
        requests = [(r["method"], r["path"]) for r in f.requests]
        assert requests == [
            ("GET", "/_proxy/client/v2/providers"),
            ("POST", "/fixture/oc/responses"),
            ("POST", "/fixture/oc/responses"),
        ], (fail, requests)
        assert not f.turns, (fail, "scripted response was not served")
        outputs = [item for item in f.posts[1]["body"]["input"]
                   if item["type"] == "function_call_output"]
        assert outputs == [{
            "type": "function_call_output", "call_id": call_id, "output": "1: " + file_line,
        }], outputs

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
    print("OK: native Responses HTTP 429 after read_file is redacted and not retried; fresh control succeeds")

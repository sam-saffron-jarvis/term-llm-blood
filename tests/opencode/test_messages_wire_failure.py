#!/usr/bin/env python3
"""Run: python3 -B tests/opencode/test_messages_wire_failure.py /absolute/path/to/term-llm."""

import json
import sys

from opencode_fixture import OC, mcall, msg


MESSAGES = "/fixture/oc/messages/v1/messages"
ERROR_MARKER = "fixture-private-messages-error-body"
FINAL = "Finished reading."


def check(binary, fail):
    call_id = "toolu_read"
    line = "actual content from the Messages fixture"
    with OC(binary) as f:
        (f.root / "notes.txt").write_text(line + "\n", encoding="utf-8")
        followup = msg(FINAL)
        if fail:
            body = {"type": "error", "error": {"type": "rate_limit_error",
                                              "message": f"{ERROR_MARKER} {f.token}"}}
            followup = (429, "application/json", json.dumps(body).encode("utf-8"))
        args = {"path": "notes.txt", "start_line": 1, "end_line": 1}
        f.turns = [mcall("read_file", args, ident=call_id), followup]

        result = f.run("ask", "--porcelain", "--no-spinner", "--tools", "read_file",
                       "-p", "opencode-go:qwen4-max-low", "Read line 1 of notes.txt.")
        requests = [(r["method"], r["path"]) for r in f.requests]
        assert requests == [("GET", "/_proxy/client/v2/providers"),
                            ("POST", MESSAGES), ("POST", MESSAGES)], (fail, requests)
        assert not f.turns, (fail, "scripted response was not served")
        outputs = [block for message in f.posts[1]["body"]["messages"]
                   if message["role"] == "user" for block in message["content"]
                   if block["type"] == "tool_result"]
        assert outputs == [{"type": "tool_result", "tool_use_id": call_id,
                            "content": "1: " + line}], outputs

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
    print("OK: native Messages HTTP failure is redacted without retry or SDK replay; fresh control succeeds")

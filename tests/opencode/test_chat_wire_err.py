#!/usr/bin/env python3
"""Run with python3 -B tests/opencode/test_chat_wire_err.py /absolute/path/to/term-llm."""

import json
import sys

from opencode_fixture import OC, answer, call


MODEL = "glm-5.4"
ERROR_MARKER = "fixture-private-glm-error-body"
FINAL = "Finished reading."


def check(binary, fail):
    args = {"path": "notes.txt", "start_line": 1, "end_line": 1}
    call_id = "oc-glm-read-1"
    file_line = "actual content from the GLM fixture"

    with OC(binary) as f:
        (f.root / args["path"]).write_text(file_line + "\n", encoding="utf-8")
        if fail:
            body = json.dumps({"error": {"message": f"{ERROR_MARKER} {f.token}"}})
            followup = (503, "application/json", body.encode("utf-8"))
        else:
            followup = answer(FINAL)
        f.turns = [call("read_file", args, ident=call_id), followup]

        # OC.run bounds the subprocess lifetime, so stalling also fails the test.
        result = f.run(
            "ask", "--porcelain", "--no-spinner", "--tools", "read_file",
            "-p", f"opencode-go:{MODEL}", "Read line 1 of notes.txt.",
        )
        requests = [(request["method"], request["path"]) for request in f.requests]
        assert requests == [
            ("GET", "/_proxy/client/v2/providers"),
            ("POST", "/fixture/oc/chat/completions"),
            ("POST", "/fixture/oc/chat/completions"),
        ], (fail, requests)
        assert not f.turns, (fail, "scripted response was not served")
        first, second = f.posts
        assert first["body"]["model"] == second["body"]["model"] == MODEL
        tool_result = second["body"]["messages"][-1]
        assert tool_result["role"] == "tool" and tool_result["tool_call_id"] == call_id, tool_result
        assert tool_result["content"] == "1: " + file_line, tool_result

        if fail:
            assert result.returncode > 0, result.returncode
            for stream, output in (("stdout", result.stdout), ("stderr", result.stderr)):
                assert ERROR_MARKER not in output, (stream, "response body leaked")
                assert f.token not in output, (stream, "proxy token leaked")
        else:
            assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
            assert result.stdout == FINAL + "\n\n", result.stdout


if __name__ == "__main__":
    check(sys.argv[1], fail=True)
    check(sys.argv[1], fail=False)
    print("OK: native GLM fails once after read_file without leaking the body; fresh control succeeds")

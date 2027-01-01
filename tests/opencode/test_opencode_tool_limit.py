#!/usr/bin/env python3
"""OpenCode Go ask enforces --max-turns around a safe read_file request.

Usage: python3 -B tests/opencode/test_opencode_tool_limit.py /absolute/path/to/term-llm

Only the synthetic loopback proxy fixture and a temporary work folder are used.
The scripted response requests the local read_file tool; no host command tool
is exposed or executed.
"""

import sys

from opencode_fixture import OC, answer, call


CHAT_PATH = "/fixture/oc/chat/completions"
DISCOVERY_PATH = "/_proxy/client/v2/providers"
MODEL = "opencode-go:deepseek-v4.1-flash-max"
NOTE_NAME = "limit-note.txt"
NOTE = "Tool limit synthetic note"
CALL_ID = "call_limit"
PROMPT = "Read the note once."
CONTROL = "Max-turns two control complete"
UNAUTHORIZED = "Unauthorized second response"


def check_file_tools(post):
    tools = post["body"].get("tools")
    assert [tool["function"]["name"] for tool in tools] == ["manage_workspace", "read_file"], tools


def check(binary):
    with OC(binary) as f:
        (f.root / NOTE_NAME).write_text(NOTE + "\n", encoding="utf-8")

        # --max-turns 1: the scripted read_file request is the only turn; the
        # run fails without issuing a second inference request.
        f.turns = [
            call("read_file", {"path": NOTE_NAME}, ident=CALL_ID),
            answer(UNAUTHORIZED),
        ]
        start = len(f.requests)
        result = f.run(
            "ask",
            "--porcelain",
            "--no-spinner",
            "--tools",
            "read_file",
            "--max-turns",
            "1",
            "-p",
            MODEL,
            PROMPT,
        )
        requests = f.requests[start:]
        assert result.returncode != 0, (
            result.returncode,
            result.stdout,
            result.stderr,
        )
        assert "exceeded max turns" in result.stderr, result.stderr
        assert UNAUTHORIZED not in result.stdout, result.stdout
        assert UNAUTHORIZED not in result.stderr, result.stderr
        assert [(q["method"], q["path"]) for q in requests] == [
            ("GET", DISCOVERY_PATH),
            ("POST", CHAT_PATH),
        ], requests
        check_file_tools(requests[1])

        # Control --max-turns 2: the same request allows one follow-up and the
        # scripted answer completes, replaying only the safe local read.
        f.turns = [
            call("read_file", {"path": NOTE_NAME}, ident=CALL_ID),
            answer(CONTROL),
        ]
        start = len(f.requests)
        result = f.run(
            "ask",
            "--porcelain",
            "--no-spinner",
            "--tools",
            "read_file",
            "--max-turns",
            "2",
            "-p",
            MODEL,
            PROMPT,
        )
        requests = f.requests[start:]
        assert result.returncode == 0, (
            result.returncode,
            result.stdout,
            result.stderr,
        )
        assert result.stdout.strip() == CONTROL, (result.stdout, result.stderr)
        assert [(q["method"], q["path"]) for q in requests] == [
            ("GET", DISCOVERY_PATH),
            ("POST", CHAT_PATH),
            ("POST", CHAT_PATH),
        ], requests
        first, second = requests[1], requests[2]
        check_file_tools(first)
        check_file_tools(second)
        messages = second["body"].get("messages")
        assert [m.get("role") for m in messages] == [
            "system",
            "user",
            "assistant",
            "tool",
            "user",
        ], messages
        assert messages[-1]["content"] == (
            "<developer>\nIMPORTANT: Do not call any tools. Use the information already retrieved "
            "and answer directly.\n</developer>"
        ), messages[-1]
        tool_result = messages[-2]
        assert tool_result.get("tool_call_id") == CALL_ID, tool_result
        assert NOTE in tool_result.get("content", ""), tool_result


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check(sys.argv[1])
    print("OK: opencode-go ask honors max-turns 1 and 2 around a read_file request")

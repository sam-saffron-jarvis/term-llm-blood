#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_tool_rows_errors.py /absolute/path/to/term-llm."""

import json
from pathlib import Path
import re
import sys
import tempfile

from chat_session_fixture import OfflineChat


TOOL = "read_file"
MISSING = "unavailable.rb"
PRESENT = "fare.rb"
BODY = "A10-FILE-BODY-SENTINEL"
PROMPT = "Try the two workspace reads in order."
ANSWER = "The second read completed."


def receipt(request, index, path):
    assistant, result = request["messages"][-2:]
    assert assistant["role"] == "assistant" and result["role"] == "tool", (assistant, result)
    call, = assistant["tool_calls"]
    assert call["id"] == result["tool_call_id"] == f"call-{index}", (call, result)
    assert call["function"]["name"] == TOOL, call
    assert json.loads(call["function"]["arguments"]) == {"path": str(path)}, call
    return result["content"]


def check(binary, root):
    with OfflineChat(binary, root, rows=28, cols=132) as fixture:
        missing = fixture.cwd / MISSING
        present = fixture.cwd / PRESENT
        present.write_text(BODY + "\n", encoding="utf-8")
        fixture.tool(TOOL, {"path": str(missing)})
        fixture.tool(TOOL, {"path": str(present)})
        fixture.reply(ANSWER)

        with fixture.launch("--tools", TOOL) as tty:
            tty.expect_idle()
            tty.send((PROMPT + "\r").encode())
            tty.expect(ANSWER)
            # A streamed answer can appear before the completed turn redraws.
            tty.expect_idle()
            screen = tty.screen()
            lines = screen.splitlines()
            rows = [(i, line) for i, line in enumerate(lines) if f"● {TOOL} (" in line]
            assert len(rows) == 2, screen
            (failure_index, failure), (success_index, success) = rows
            assert f"{MISSING})" in failure and re.search(r"\bfailed\b", failure), screen
            assert f"{PRESENT})" in success and not re.search(r"\bfailed\b", success), screen
            assert f"○ {TOOL}" not in screen, screen
            prompt_index = next((i for i, line in enumerate(lines) if PROMPT in line), -1)
            answer_index = next((i for i, line in enumerate(lines) if ANSWER in line), -1)
            assert 0 <= prompt_index < failure_index < success_index < answer_index, screen
            tty.send(b"/quit\r")

        # Inspect the captured continuations only after exit, so extra requests
        # cannot be concealed by sampling the request list too early.
        assert len(fixture.requests) == 3, fixture.requests
        first, retry, final = fixture.requests
        error = receipt(retry, 0, missing)
        result = receipt(final, 1, present)
        assert error.strip() and BODY not in error, error
        assert BODY in result, result
        assert retry["messages"][:-2] == first["messages"], retry
        assert final["messages"][:-2] == retry["messages"], final
        assert [(m["role"], m["content"]) for m in final["messages"] if m["role"] == "user"] == [
            ("user", PROMPT)
        ], final
        for raw in (*error.strip().splitlines(), BODY):
            if raw.strip():
                assert raw.strip() not in screen, (raw, screen)
        assert not missing.exists()
        assert present.read_text(encoding="utf-8") == BODY + "\n"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"Usage: {sys.argv[0]} /absolute/path/to/term-llm")
    with tempfile.TemporaryDirectory(prefix="blood-a10-errors-") as tmp:
        check(Path(sys.argv[1]), Path(tmp).resolve())
    print("OK: failed and successful read rows persist in order without exposing results")

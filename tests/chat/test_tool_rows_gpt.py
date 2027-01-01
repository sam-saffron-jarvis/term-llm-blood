#!/usr/bin/env python3
"""Offline delegated ChatGPT PTY regression for persistent compact tool rows."""

import json
import re
import sys
from pathlib import Path

from chatgpt_driver import GPT
from chat_session_fixture import Terminal
from test_tools_gpt import CALL_ID, result_items, tool_turn


ROUTE = "chatgpt:gpt-6.2-sol-medium"
PROMPT = "Check the synthetic fare calculation."
ANSWER = "The synthetic fare calculation looks correct."
RECEIPT_MARKER = "A10-PRIVATE-FARE-RECEIPT-531"


def check():
    with GPT() as g:
        fare = g.root / "fare.rb"
        fare.write_text(f"# {RECEIPT_MARKER}\n", encoding="utf-8")
        arguments = {"path": str(fare)}
        g.turns = [tool_turn(json.dumps(arguments)), ANSWER]
        argv = [g.binary, "chat", "-p", ROUTE, "--no-spinner", "@developer"]
        env = {**g.env, "NO_COLOR": "1", "TERM_LLM_SKIP_UPDATE_CHECK": "1"}
        tty = Terminal(g.binary, argv, env, g.root, rows=30, cols=120)
        try:
            tty.expect_idle()
            assert not g.requests, g.requests
            tty.send((PROMPT + "\r").encode())
            # Wait for the idle frame, not a partial answer or the activity footer.
            tty.expect_idle()
            screen = tty.screen()
            rows = screen.splitlines()
            tool_rows = [i for i, row in enumerate(rows) if "read_file" in row]
            assert len(tool_rows) == 1, screen
            tool_row, = tool_rows
            assert re.fullmatch(
                rf"● read_file \((?:{re.escape(str(fare.parent))}/)?fare\.rb\)"
                r"(?: \(CTRL\+e to expand\))?", rows[tool_row].strip(),
            ), screen
            prompt_row, = [i for i, row in enumerate(rows) if PROMPT in row]
            answer_row, = [i for i, row in enumerate(rows) if ANSWER in row]
            assert prompt_row < tool_row < answer_row, screen
            assert screen.count("fare.rb") == 1, screen
            assert RECEIPT_MARKER not in screen, screen

            tty.send(b"\x05")  # Ctrl+E: preserve the existing detailed receipt.
            tty.expect(RECEIPT_MARKER)
            assert ANSWER in tty.screen(), tty.screen()
            tty.send(b"/quit\r")
            tty.finish()
        finally:
            tty.close()

        assert g.gets >= 1, "ChatGPT discovery did not run"
        assert len(g.requests) == 2, g.requests
        initial, continuation = g.requests
        for request in g.requests:
            assert request["model"] == "gpt-6.2-sol", request
            assert request["reasoning"]["effort"] == "medium", request
        assert any(item.get("role") == "developer" and
                   "You are a developer agent" in item["content"]
                   for item in initial["input"]), initial
        assert [item["content"] for item in initial["input"]
                if item.get("role") == "user"] == [PROMPT], initial
        assert any(tool.get("type") == "function" and tool.get("name") == "read_file"
                   for tool in initial["tools"]), initial
        assert result_items(initial) == [], initial
        call, = [item for item in continuation["input"] if item.get("type") == "function_call"]
        assert call["name"] == "read_file" and call["call_id"] == CALL_ID, call
        assert json.loads(call["arguments"]) == arguments, call
        output, = result_items(continuation)
        assert output["call_id"] == CALL_ID and RECEIPT_MARKER in output["output"], output


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    check()
    print("OK: delegated ChatGPT renders one compact read_file row before its completed answer")

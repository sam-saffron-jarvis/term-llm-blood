#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_tool_rows_batch.py /absolute/path/to/term-llm."""

import json
from pathlib import Path
import sys
import tempfile

from chat_driver import _turn_packets
from chat_session_fixture import OfflineChat
from developer_context_fixture import authored_user, offers_plan


TOOL = "read_file"
PROMPT = "Inspect the three fixture files."
FIRST_INTRO = "I will inspect the first pair together."
SECOND_INTRO = "I will inspect the remaining file next."
ANSWER = "The three files have been checked."
TIMEOUT = 8


def queue_batch(fixture, intro, calls):
    # OfflineChat accepts a pre-encoded SSE reply; keep every call in a single
    # assistant response, including split argument deltas and the tool finish.
    fixture.reply(b"".join(_turn_packets({"text": intro, "calls": calls})))


def check_round(previous, followup, intro, calls, contents):
    messages = followup["messages"]
    prefix = previous["messages"]
    assert messages[:len(prefix)] == prefix, messages
    assistant, *receipts = messages[len(prefix):]
    assert assistant["role"] == "assistant" and assistant["content"] == intro, assistant
    actual_calls = [
        (call["id"], call["function"]["name"], json.loads(call["function"]["arguments"]))
        for call in assistant["tool_calls"]
    ]
    assert actual_calls == calls, actual_calls
    assert [(m["role"], m["tool_call_id"], m["content"]) for m in receipts] == [
        ("tool", call_id, f"1: {content}")
        for (call_id, _, _), content in zip(calls, contents)
    ], receipts


def check(binary, root):
    with OfflineChat(binary, root, rows=32, cols=160) as fixture:
        names = ["fare.rb", "route.rb", "zone.rb"]
        contents = ["RESULT_FARE", "RESULT_ROUTE", "RESULT_ZONE"]
        calls = []
        for name, content in zip(names, contents):
            path = fixture.cwd / name
            path.write_text(content, encoding="utf-8")
            calls.append((f"read-{path.stem}", TOOL, {"path": str(path)}))
        queue_batch(fixture, FIRST_INTRO, calls[:2])
        queue_batch(fixture, SECOND_INTRO, calls[2:])
        fixture.reply(ANSWER)

        with fixture.launch("-p", "ollama:fixture:latest", "@developer") as tty:
            tty.expect_idle(timeout=TIMEOUT)
            tty.send((PROMPT + "\r").encode())
            # Wait for the completed, idle turn, not the in-flight SSE paint.
            tty.expect_idle(timeout=TIMEOUT)
            screen = tty.screen()
            lines = screen.splitlines()
            labels = [f"● {TOOL} ({fixture.cwd / name})" for name in names]
            expected = [PROMPT, FIRST_INTRO, *labels[:2], SECOND_INTRO, labels[2], ANSWER]
            positions = []
            for text in expected:
                matches = [i for i, line in enumerate(lines) if text in line]
                assert len(matches) == 1, (text, screen)
                positions.extend(matches)
            assert positions == sorted(set(positions)), screen
            assert sum(f"● {TOOL}" in line for line in lines) == len(calls), screen
            assert f"○ {TOOL}" not in screen, screen
            assert not any(content in screen for content in contents), screen
            tty.send(b"/quit\r")

        # Exact request and receipt sequences catch skipped, repeated, merged,
        # and reordered dispatches without relying on terminal repaint counts.
        assert len(fixture.requests) == 3, fixture.requests
        initial, next_round, final = fixture.requests
        user = initial["messages"][-1]
        assert user["role"] == "user"
        assert authored_user(user["content"], plan=offers_plan(initial)) == PROMPT
        check_round(initial, next_round, FIRST_INTRO, calls[:2], contents[:2])
        check_round(next_round, final, SECOND_INTRO, calls[2:], contents[2:])


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(__doc__)
    with tempfile.TemporaryDirectory(prefix="batch-") as tmp:
        check(sys.argv[1], Path(tmp).resolve())
    print("OK: batched and subsequent read calls persist once each in PTY order")

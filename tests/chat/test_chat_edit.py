#!/usr/bin/env python3
"""Run with python3 -B tests/chat/test_chat_edit.py ./term-llm."""

from chat_driver import Chat


UP = b"\x1b[A"
LEFT = b"\x1b[D"
RIGHT = b"\x1b[C"
DELETE = b"\x1b[3~"
BACKSPACE = b"\x7f"
CTRL_A = b"\x01"
ENTER = b"\r"


def assert_prompt(s, count, expected):
    assert len(s.requests) == count, s.requests
    messages = s.requests[-1]["messages"]
    assert messages[-1]["role"] == "user", messages
    assert messages[-1]["content"] == expected, messages


with Chat(turns=[["Editor reply"], ["Recall reply"], ["Paste reply"]]) as s:
    # Cross both two- and four-byte characters, then delete on either side.
    s.send("Aé茶🙂Z")
    s.send(LEFT * 2 + DELETE + BACKSPACE + LEFT)
    s.send("Ω")
    s.send(RIGHT + b"!" + ENTER)
    s.expect("Editor reply")
    assert_prompt(s, 1, "AΩé!Z")

    s.send(UP + CTRL_A + b"Recalled: " + ENTER)
    s.expect("Recall reply")
    assert_prompt(s, 2, "Recalled: AΩé!Z")

    pasted = "first paste line\n第二行"
    s.send(b"\x1b[200~" + pasted.encode() + b"\x1b[201~")
    # Give the event loop time to handle the paste without pressing Enter.
    s.read(0.4)
    assert len(s.requests) == 2, s.requests

    s.send(ENTER)
    s.expect("Paste reply")
    assert_prompt(s, 3, pasted)
    assert s.quit() == 0, s.text
    assert len(s.requests) == 3, s.requests

print("OK: chat edits Unicode, recalls prompts, and submits multiline paste only on Enter")

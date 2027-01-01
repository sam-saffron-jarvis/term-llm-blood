#!/usr/bin/env python3
"""Escaped Unicode controls in a read_file argument must stay inert.

Run: python3 -B tests/chat/test_tool_rows_controls.py /absolute/path/to/term-llm

The provider stream carries JSON \\uXXXX escapes for an OSC title, a private
CSI mode, a C1 OSC string and bidi overrides inside a synthetic read_file
path. Blood must read the real synthetic file without emitting any of those
controls to the PTY, and the completed answer must remain usable.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import tempfile
from time import monotonic

from ask_driver import encode, tool
from chat_driver import Chat
from chat_session_fixture import Screen


PROMPT = "Read the synthetic control probe note once."
ANSWER = "A10 control probe answer is readable."
RECEIPT = "A10_CONTROL_RECEIPT_6f2c"
CONTENT = f"{RECEIPT}\nsecond benign line\n"
CALL_ID = "a10-control-call"

OSC_PROBE = "A10_OSC_TITLE_PROBE"
C1_OSC_PROBE = "A10_C1_OSC_PROBE"
SAFE_NAME = "a10-safe-note.txt"
# A real path component on disk: controls are JSON-escaped only on the wire.
EVIL_NAME = (
    "a10-"
    f"\x1b]0;{OSC_PROBE}\x07"
    "\x1b[?9876h"
    f"\u009d0;{C1_OSC_PROBE}\u009c"
    "safe-"
    "\u202e\u2066\u2067\u2069"
    "note.txt"
)
ESCAPED_CODES = ("001b", "0007", "009d", "009c", "202e", "2066", "2067", "2069")
ROW = re.compile(
    rf"^\s*● read_file \({re.escape(SAFE_NAME)}\) · failed(?: \(CTRL\+e to expand\))?\s*$"
)
ROWS, COLS = 32, 120


def escaped_tool_turn() -> bytes:
    """SSE turn whose tool-call arguments contain only JSON \\uXXXX controls."""
    arguments = json.dumps({"path": EVIL_NAME}, ensure_ascii=True)
    call = tool(id=CALL_ID, name="read_file", arguments=arguments)
    finish = {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}
    wire = encode(call) + encode(finish) + b"data: [DONE]\n\n"
    for code in ESCAPED_CODES:
        assert f"u{code}".encode() in wire, code
        assert chr(int(code, 16)).encode("utf-8") not in wire, code
    return wire


def rendered_screen(raw: bytes) -> str:
    """Replay the PTY bytes through the shared no-pyte terminal emulator."""
    screen = Screen(ROWS, COLS)
    screen.feed(raw.decode("utf-8", errors="replace"))
    return screen.text()


def wait_screen(chat: Chat, predicate, timeout: float = 6.0) -> str:
    deadline = monotonic() + timeout
    while True:
        screen = rendered_screen(chat.raw)
        if predicate(screen):
            return screen
        if monotonic() >= deadline or chat._eof:
            raise AssertionError(screen)
        chat.read(0.025)


def check(binary: str) -> None:
    turn = escaped_tool_turn()
    with Chat(
        args=("--tools", "read_file"),
        turns=[[turn], [ANSWER]],
        start=0.08,
        gap=0.06,
        cols=COLS,
        rows=ROWS,
    ) as chat:
        root = Path(chat.root).resolve()
        victim = root / EVIL_NAME
        victim.write_text(CONTENT, encoding="utf-8")

        chat.send(PROMPT + "\r")
        chat.expect(ANSWER, timeout=8)
        chat.expect_idle(timeout=8)
        screen = wait_screen(
            chat,
            lambda text: ANSWER in text and text.rstrip().endswith("fixture · tools:read_file")
            and SAFE_NAME in text,
        )

        # Assert the final rendered screen, never a stale accumulated frame.
        lines = screen.splitlines()
        prompt_rows = [i for i, line in enumerate(lines) if PROMPT in line]
        tool_rows = [i for i, line in enumerate(lines) if ROW.fullmatch(line)]
        answer_rows = [i for i, line in enumerate(lines) if ANSWER in line]
        assert prompt_rows and tool_rows and answer_rows, screen
        assert prompt_rows[0] < tool_rows[0] < answer_rows[0], screen
        assert screen.count(SAFE_NAME) == 1, screen
        assert screen.count(ANSWER) == 1, screen
        assert RECEIPT not in screen, screen

        # The controls really were escaped on the provider wire; they must not
        # appear decoded in any PTY byte, including OSC, C1 and bidi controls.
        forbidden = (
            ("osc title prefix", b"\x1b]0;"),
            ("osc title", b"\x1b]0;" + OSC_PROBE.encode()),
            ("private csi prefix", b"\x1b[?9876"),
            ("private csi", b"\x1b[?9876h"),
            ("c1 osc prefix", b"\xc2\x9d0;"),
            ("c1 osc", b"\xc2\x9d0;" + C1_OSC_PROBE.encode()),
            ("c1 st", b"\xc2\x9c"),
            ("bel", b"\x07"),
            ("rlo", "\u202e".encode()),
            ("lri", "\u2066".encode()),
            ("rli", "\u2067".encode()),
            ("pdi", "\u2069".encode()),
        )
        for label, sequence in forbidden:
            assert sequence not in chat.raw, (label, sequence, chat.raw[-1200:])
        assert RECEIPT.encode() not in chat.raw, "read result leaked outside details"

        # The existing workspace guard rejects control-bearing paths before reading.
        assert len(chat.requests) == 2, ("unexpected tool replay", chat.requests)
        initial, followup = chat.requests
        assert initial["messages"][-1] == {"role": "user", "content": PROMPT}
        messages = followup["messages"]
        assert messages[:-2] == initial["messages"], messages
        assistant, result = messages[-2:]
        assert [assistant["role"], result["role"]] == ["assistant", "tool"], messages
        call, = assistant["tool_calls"]
        assert call["id"] == result["tool_call_id"] == CALL_ID, (call, result)
        assert call["function"]["name"] == "read_file", call
        assert json.loads(call["function"]["arguments"]) == {"path": EVIL_NAME}, call
        assert result["content"] == "Tool error: invalid or protected workspace path", result

        assert chat.quit() == 0, chat.text[-900:]
    assert len(chat.requests) == 2, chat.requests


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(__doc__)
    binary = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="a10-controls-") as temp:
        check(str(binary))
    print("OK: escaped Unicode controls in a read_file name stay inert and answers remain usable")

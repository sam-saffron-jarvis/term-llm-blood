#!/usr/bin/env python3
"""Gate the follow-up provider round and check read_file is already inline.

Run with python3 -B tests/chat/test_tool_rows_live.py /absolute/path/to/term-llm.

The round-one provider response calls read_file once. Round two's request is
allowed through to the loopback fixture, but its final answer is held until the
PTY screen is inspected. The completed compact read_file row must already be in
the normal transcript before that final answer is released, and must stay there
once the answer arrives. No real provider, session data or external host is used.
"""

import argparse
import json
from pathlib import Path
import re
import threading
from tempfile import TemporaryDirectory

from chat_session_fixture import OfflineChat


TOOL = "read_file"
SOURCE = "fare.rb"
CANARY = "LIVE_GATE_CANARY_4f2a"
PROMPT = "Inspect the fare helper once."
ANSWER = "The fare helper was inspected before this answer arrived."
ROW = "● read_file (fare.rb)"
HINT = "(CTRL+e to expand)"
TRACE = f"Output: 1: {CANARY}"
ROW_LINE = re.compile(
    r"^\s*● read_file \(fare\.rb\)(?: \(CTRL\+e to expand\))?\s*$"
)


class GatedPlans:
    """Script round one, then hold round two until the PTY check releases it."""

    def __init__(self, first, second, timeout=20):
        self.first = first
        self.second = second
        self.timeout = timeout
        self.arrived = threading.Event()
        self.released = threading.Event()

    def __len__(self):
        # Extra rounds still reach Handler's plan lookup and get a 409, so a
        # replayed call is recorded in chat.requests and caught at the end.
        return 64

    def __getitem__(self, index):
        if index == 0:
            return self.first
        if index == 1:
            self.arrived.set()
            if not self.released.wait(self.timeout):
                return None
            return self.second
        return None


def dialogue(request):
    return [(message["role"], message.get("content"))
            for message in request["messages"]
            if message["role"] not in ("system", "developer")]


def check_rounds(first, second):
    names = sorted(tool["function"]["name"] for tool in first.get("tools", [])
                   if tool.get("type") == "function")
    assert names == ["manage_workspace", TOOL], first
    assert dialogue(first) == [("user", PROMPT)], first
    assert second["messages"][:-2] == first["messages"], second
    assistant, result = second["messages"][-2:]
    assert assistant["role"] == "assistant" and result["role"] == "tool", second
    assert not assistant.get("content"), assistant
    call, = assistant.get("tool_calls", [])
    assert call["id"] == "call-0" and call["type"] == "function", call
    assert call["function"]["name"] == TOOL, call
    assert json.loads(call["function"]["arguments"]) == {"path": SOURCE}, call
    assert result["tool_call_id"] == call["id"], result
    assert f"1: {CANARY}" in result["content"], result


def check_normal_screen(tty, *, answered):
    """Assert against the current emulated screen, never accumulated PTY bytes."""
    screen = tty.screen()
    lines = screen.splitlines()
    rows = [line for line in lines if line.lstrip().startswith("● read_file")]
    assert len(rows) == 1 and ROW_LINE.fullmatch(rows[0]), screen
    assert screen.count(ROW) == 1, screen
    assert screen.count(HINT) <= 1, screen
    for hidden in (CANARY, "read_file |", '{"path"', "○ read_file"):
        assert hidden not in screen, (hidden, screen)
    assert PROMPT in screen, screen
    assert screen.index(PROMPT) < screen.index(ROW), screen
    if answered:
        assert screen.count(ANSWER) == 1, screen
        assert screen.index(ROW) < screen.index(ANSWER), screen
    else:
        assert ANSWER not in screen, screen
    return screen


def check(binary):
    with TemporaryDirectory(prefix="live-") as temp:
        root = Path(temp).resolve()
        with OfflineChat(binary, root, rows=30, cols=120) as chat:
            (chat.cwd / SOURCE).write_text(CANARY + "\n", encoding="utf-8")
            gate = GatedPlans(
                ("tool", (TOOL, {"path": SOURCE})),
                ("reply", ANSWER),
            )
            chat.plans = gate
            try:
                with chat.launch("--no-search", "--tools", TOOL) as tty:
                    tty.expect_idle()
                    tty.send((PROMPT + "\r").encode())

                    # Round two has arrived with the tool receipt, while the
                    # fixture is still withholding its final answer.
                    assert gate.arrived.wait(10), "the follow-up provider round never arrived"
                    assert len(chat.requests) == 2, chat.requests
                    check_rounds(chat.requests[0], chat.requests[1])
                    # The answer is still held, so the completed row must be
                    # observable on the normal screen before any final delta.
                    tty.expect(ROW, timeout=5)
                    check_normal_screen(tty, answered=False)
                    assert "Details on" not in tty.screen()

                    # Ctrl+E and resize while waiting, not just on the idle transcript.
                    tty.send(b"next draft\x05")
                    tty.expect(TRACE)
                    tty.expect("next draft")
                    tty.send(b"\x05")
                    tty.expect(HINT)
                    check_normal_screen(tty, answered=False)
                    tty.resize(18, 31)
                    tty.expect(ROW)
                    tty.expect("next draft")
                    narrow = tty.screen()
                    assert narrow.count(ROW) == 1 and HINT not in narrow and CANARY not in narrow, narrow
                    tty.resize(30, 120)
                    tty.expect(HINT)
                    tty.expect("next draft")
                    check_normal_screen(tty, answered=False)
                    tty.send(b"\x15")  # clear the draft without interrupting the provider
                    gate.released.set()
                    tty.expect(ANSWER, timeout=10)
                    tty.expect_idle(timeout=10)
                    final = check_normal_screen(tty, answered=True)
                    assert final.count(ROW) == 1, final
                    assert len(chat.requests) == 2, chat.requests

                    # Existing details still expand the original local trace,
                    # and hiding them again restores the compact normal screen.
                    tty.send(b"\x05")  # Ctrl+E
                    tty.expect("Details on")
                    tty.expect(TRACE)
                    expanded = tty.screen()
                    rows = [line for line in expanded.splitlines()
                            if line.lstrip().startswith("● read_file")]
                    assert len(rows) == 1 and ROW_LINE.fullmatch(rows[0]), expanded
                    assert expanded.count(ROW) == 1 and ANSWER in expanded, expanded
                    assert CANARY in expanded, expanded
                    assert len(chat.requests) == 2, chat.requests

                    tty.send(b"\x05")
                    tty.expect("Details off")
                    check_normal_screen(tty, answered=True)
                    assert len(chat.requests) == 2, chat.requests

                    tty.send(b"/quit\r")
                assert len(chat.requests) == 2, chat.requests
            finally:
                gate.released.set()
            assert (chat.cwd / SOURCE).read_text(encoding="utf-8") == CANARY + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    args = parser.parse_args()
    if not args.binary.is_absolute():
        parser.error("binary must be an absolute path")
    check(args.binary)
    print("OK: completed read_file row is visible before the gated final answer arrives")

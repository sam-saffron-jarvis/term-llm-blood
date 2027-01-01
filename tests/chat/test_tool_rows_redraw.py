#!/usr/bin/env python3
"""Check completed tool redraws: python3 -B test_tool_rows_redraw.py /abs/path/to/term-llm."""

import re
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from chat_session_fixture import OfflineChat


PROMPT = "Check the synthetic fare fixture once."
ANSWER = "The fare fixture was checked."
DRAFT = "Keep this exact draft through both redraws."
NEXT_ANSWER = "The preserved draft arrived."
CANARY = "A10_REDRAW_FILE_CONTENT_60b5"
TRACE = f"Output: 1: {CANARY}"
COMPACT = re.compile(
    r"^\s*● read_file \((?:[^)]*/)?fare\.rb\)(?:\s+\(CTRL\+e to expand\))?\s*$"
)


def check_screen(tty, *, expanded, drafting):
    screen = tty.screen()
    lines = screen.splitlines()
    # Count physical rows on the current screen, not matches in accumulated PTY bytes.
    rows = [i for i, line in enumerate(lines) if line.lstrip().startswith("● read_file")]
    assert len(rows) == 1 and COMPACT.fullmatch(lines[rows[0]]), screen
    prompt = [i for i, line in enumerate(lines) if PROMPT in line]
    answer = [i for i, line in enumerate(lines) if ANSWER in line]
    assert len(prompt) == len(answer) == 1 and prompt[0] < rows[0] < answer[0], screen
    if expanded:
        assert TRACE in screen, screen
    else:
        assert CANARY not in screen and "read_file |" not in screen, screen
    if drafting:
        assert screen.count(DRAFT) == 1, screen


def check(binary):
    with TemporaryDirectory(prefix="a10-redraw-") as temp:
        with OfflineChat(binary, Path(temp).resolve(), rows=28, cols=140) as fixture:
            fare = fixture.cwd / "fare.rb"
            fare.write_text(CANARY + "\n", encoding="utf-8")
            fixture.tool("read_file", {"path": str(fare)})
            fixture.reply(ANSWER)
            fixture.reply(NEXT_ANSWER)

            with fixture.launch("--tools", "read_file") as tty:
                tty.expect("Type a message")
                tty.send(PROMPT.encode() + b"\r")
                continuation = fixture.wait_request(1)
                receipt, = (m for m in continuation["messages"] if m["role"] == "tool")
                assert receipt["tool_call_id"] == "call-0", receipt
                assert f"1: {CANARY}" in receipt["content"], receipt
                tty.expect(ANSWER)
                tty.expect_idle()
                check_screen(tty, expanded=False, drafting=False)

                tty.send(DRAFT.encode())
                tty.expect(DRAFT)
                tty.send(b"\x05")  # Ctrl+E
                tty.expect("Details on")
                tty.expect(TRACE)
                check_screen(tty, expanded=True, drafting=True)
                assert len(fixture.requests) == 2, fixture.requests

                tty.send(b"\x05")
                tty.expect("Details off")
                check_screen(tty, expanded=False, drafting=True)
                assert len(fixture.requests) == 2, fixture.requests

                # Submitting verifies the visible draft was preserved in editor state.
                # The new turn must not replay the old call, receipt, or display row.
                tty.send(b"\r")
                messages = fixture.wait_request(2)["messages"]
                assert all(not m.get("tool_calls") and not m.get("tool_call_id") for m in messages), messages
                assert [(m["role"], m["content"]) for m in messages if m["role"] != "system"] == [
                    ("user", PROMPT), ("assistant", ANSWER), ("user", DRAFT),
                ], messages
                tty.expect(NEXT_ANSWER)
                tty.expect_idle()
                check_screen(tty, expanded=False, drafting=False)
                tty.send(b"/quit\r")

            assert len(fixture.requests) == 3, fixture.requests


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(__doc__)
    check(sys.argv[1])
    print("OK: Ctrl+E redraws one tool row without losing the draft or replaying the call")

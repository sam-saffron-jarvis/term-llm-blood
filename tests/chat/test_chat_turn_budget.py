#!/usr/bin/env python3
"""A final tool batch runs, but never opens an over-budget provider request."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from chat_session_fixture import OfflineChat


WARNING = "WARNING: agent is out of turns after 2 turns."
ERROR = "agentic loop exceeded max turns (2)"


def check(binary, root):
    with OfflineChat(binary, root, rows=32, cols=160) as chat:
        for i in (1, 2):
            (chat.cwd / f"file-{i}.txt").write_text(f"fixture receipt {i}\n", encoding="utf-8")
            chat.tool("read_file", {"path": f"file-{i}.txt"})
        chat.reply("This reply must stay unrequested.")
        with chat.launch("--tools", "read_file", "--max-turns", "2",
                         "--prompt", "Read the two files in separate turns.") as tty:
            tty.expect(ERROR)
            tty.expect_idle()
            initial, followup = chat.requests
            assert any(t["function"]["name"] == "read_file" for t in initial["tools"]), initial
            receipt, reminder = followup["messages"][-2:]
            assert receipt["role"] == "tool", followup
            assert "fixture receipt 1" in receipt["content"], followup
            assert reminder == {
                "role": "user",
                "content": "<developer>\nIMPORTANT: Do not call any tools. "
                           "Use the information already retrieved and answer directly.\n</developer>",
            }, reminder
            screen = tty.screen()
            assert WARNING in screen and ERROR in screen, screen
            assert "● read_file (file-2.txt)" in screen, screen
            assert "· failed" not in screen and "· denied" not in screen, screen
            assert len(chat.requests) == 2, chat.requests
            tty.send(b"/quit\r")
        assert len(chat.requests) == 2, chat.requests


if __name__ == "__main__":
    with TemporaryDirectory(prefix="chat-budget-") as tmp:
        check(sys.argv[1], Path(tmp).resolve())
    print("OK: final tool work completes before the turn-budget error")

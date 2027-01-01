#!/usr/bin/env python3
"""A completed tool batch stays in the live request prefix, not in the editor."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from chat_session_fixture import OfflineChat


with TemporaryDirectory(prefix="tool-history-") as temp:
    with OfflineChat(Path(sys.argv[1]).resolve(), Path(temp).resolve()) as chat:
        (chat.cwd / "evidence.txt").write_text("REPLAY_EVIDENCE", encoding="utf-8")
        chat.tool("read_file", {"path": "evidence.txt"})
        chat.reply("Evidence collected.")
        chat.reply("Receipt recalled.")
        chat.reply("Different model.")

        with chat.launch("--tools", "read_file") as tty:
            tty.expect_idle()
            tty.send(b"Read the evidence.\r")
            tty.expect_idle()
            continuation = chat.wait_request(1)["messages"]
            call, receipt = continuation[-2:]
            assert call["tool_calls"][0]["id"] == receipt["tool_call_id"], continuation
            assert receipt["content"] == "1: REPLAY_EVIDENCE", continuation
            assert "REPLAY_EVIDENCE" not in tty.screen(), tty.screen()

            # Change the file. The result is context, not another dispatch.
            (chat.cwd / "evidence.txt").write_text("DO_NOT_READ_AGAIN", encoding="utf-8")
            tty.send(b"Recall the receipt.\r")
            tty.expect_idle()
            followup = chat.wait_request(2)["messages"]
            assert followup == continuation + [
                {"role": "assistant", "content": "Evidence collected."},
                {"role": "user", "content": "Recall the receipt."},
            ], followup

            # The raw observation is not replayed to a different route.
            tty.send(b"/model ollama:other-model\r")
            tty.send(b"Keep going.\r")
            tty.expect_idle()
            switched = chat.wait_request(3)
            assert switched["model"] == "other-model", switched
            assert all(m["role"] != "tool" and "tool_calls" not in m for m in switched["messages"]), switched
            assert len(chat.requests) == 4, chat.requests
            tty.send(b"/quit\r")

print("OK: original tool receipts replay only to the same live route")

#!/usr/bin/env python3
"""Recover mixed tool errors without dispatching a rejected call."""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from ask_driver import tool
from chat_driver import _turn_packets
from chat_session_fixture import OfflineChat


def check(binary, root):
    with OfflineChat(binary, root, rows=30, cols=140) as fixture:
        (fixture.cwd / "present.rb").write_text("FILE_BODY_SENTINEL", encoding="utf-8")
        calls = [
            tool(id="bad", index=0, name="read_file", arguments='{"path":"present.rb"'),
            tool(id="unknown", index=1, name="write_file", arguments=json.dumps(
                {"path": str(fixture.cwd / "marker.txt"), "content": "unexpected"})),
            tool(id="good", index=2, name="read_file", arguments='{"path":"present.rb"}'),
            tool(id="good", index=3, name="read_file", arguments='{"path":"missing.rb"}'),
        ]
        fixture.reply(b"".join(_turn_packets(calls)))
        fixture.reply("Recovered mixed batch.")
        with fixture.launch("--tools", "read_file") as tty:
            tty.expect_idle()
            tty.send(b"Inspect the fixture.\r")
            tty.expect("Recovered mixed batch.")
            request = fixture.wait_request(1)
            tty.send(b"/quit\r")

        assert len(fixture.requests) == 2, fixture.requests
        assistant, *results = request["messages"][-4:]
        assert assistant["role"] == "assistant", assistant
        assert [call["id"] for call in assistant["tool_calls"]] == ["bad", "unknown", "good"], assistant
        assert assistant["tool_calls"][0]["function"]["arguments"] == "{}", assistant
        assert [(m["role"], m["tool_call_id"]) for m in results] == [
            ("tool", "bad"), ("tool", "unknown"), ("tool", "good")
        ], results
        assert results[0]["content"].startswith('Error: invalid JSON arguments for tool "read_file"'), results
        assert "the call was NOT executed" in results[0]["content"], results
        assert results[1]["content"] == "Error: tool not registered: write_file", results
        assert "FILE_BODY_SENTINEL" in results[2]["content"], results
        assert not (fixture.cwd / "marker.txt").exists()


if __name__ == "__main__":
    with TemporaryDirectory(prefix="chat-batch-") as temporary:
        check(Path(sys.argv[1]).resolve(), Path(temporary).resolve())
    print("OK: mixed chat batch errors and duplicate IDs do not block a valid sibling")

#!/usr/bin/env python3
"""A chat profile shell grant does not authorize the rest of a compound command."""

from pathlib import Path
import sys
import tempfile

from chat_session_fixture import OfflineChat


def check(binary):
    with tempfile.TemporaryDirectory(prefix="chat-shell-allow-") as tmp:
        with OfflineChat(binary, Path(tmp).resolve(), cols=140, rows=30) as fixture:
            marker = fixture.cwd / "not-approved.txt"
            fixture.tool("shell", {"command": "pwd"})
            fixture.tool("shell", {"command": f"pwd && touch {marker.name}"})
            fixture.reply("Fixture completed.")
            with fixture.launch("--approval", "prompt", "--tools", "shell",
                                "-p", "ollama:fixture:latest", "@developer") as tty:
                tty.expect_idle()
                tty.send(b"Inspect the working directory.\r")
                tty.expect("touch not-approved.txt")
                allowed = fixture.wait_request(1)["messages"][-1]
                assert allowed["role"] == "tool" and allowed["tool_call_id"] == "call-0", allowed
                assert str(fixture.cwd.resolve()) in allowed["content"], allowed

                tty.expect("y/n")
                assert "touch not-approved.txt" in tty.screen(), tty.screen()
                assert not marker.exists(), "compound command ran before approval"
                tty.send(b"n")
                tty.expect("Fixture completed.")
                denied = fixture.wait_request(2)["messages"][-1]
                assert denied["role"] == "tool" and denied["tool_call_id"] == "call-1", denied
                assert "denied" in denied["content"].lower() or "not allowed" in denied["content"].lower(), denied
                tty.send(b"/quit\r")
            assert not marker.exists(), "denied compound command created its marker"


if __name__ == "__main__":
    check(sys.argv[1])

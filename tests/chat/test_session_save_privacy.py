#!/usr/bin/env python3
"""Check /save label privacy in a real PTY with synthetic loopback inference."""

from pathlib import Path
import re
import sys
import tempfile

from chat_session_fixture import OfflineChat
from test_session_journey import no_next_request, saved


FILE = "Attachpathcanary"
BODY = "Attachmentbodycanary"
PROMPT_CANARY = "Authoredcredentialcanary"
EXPLICIT_CANARY = "Explicitcredentialcanary"
AUTHORED_SECRET = f"bEaReR {PROMPT_CANARY}"
AUTHORED_SAFE = "Summarize these notes"
LABEL = "summarize-these-notes"


def reject_name(tty, args, db):
    before = db.read_bytes()
    tty.send(f"/save {args}".encode())
    tty.expect(EXPLICIT_CANARY)
    tty.send(b"\r")
    tty.expect("Invalid session name.")
    assert EXPLICIT_CANARY not in tty.screen()
    assert db.read_bytes() == before, "invalid label touched the store"


def label_privacy(binary, root):
    with OfflineChat(binary, root) as fixture:
        (fixture.cwd / FILE).write_text(BODY + "\n", encoding="utf-8")
        fixture.reply("First privacy fixture reply")
        fixture.reply("Second privacy fixture reply")
        with fixture.launch() as tty:
            tty.expect_idle()
            tty.send((AUTHORED_SECRET + "\r").encode())
            tty.expect("First privacy fixture reply")  # drain the PTY while the turn runs
            assert fixture.wait_request(0)["messages"][-1]["content"] == AUTHORED_SECRET
            tty.expect_idle()
            sessions, turns, names = saved(fixture.db)
            (number, _), = sessions
            assert [turn[2] for turn in turns] == ["[redacted]"] and not names
            reject_name(tty, f"token={EXPLICIT_CANARY}", fixture.db)

            # When all saved input is redacted, the slug must be a timestamp, not
            # the redaction placeholder or a slugged form of the credential.
            tty.send(b"/save\r")
            tty.expect("Saved session as 'session-")
            (named_number, timestamp_name), = saved(fixture.db)[2]
            assert named_number == number and re.fullmatch(r"session-[0-9]+", timestamp_name)

            tty.send(f"/file {FILE}\r".encode())
            # Go files.go asks for a first-use directory grant and embeds text
            # after the authored prompt, not before it.
            tty.expect("Directory Access")
            tty.send(b"\r")
            tty.expect(f"Attached {FILE}")
            tty.send((AUTHORED_SAFE + "\r").encode())
            tty.expect("Second privacy fixture reply")
            prompt = fixture.wait_request(1)["messages"][-1]["content"]
            assert FILE in prompt and BODY in prompt and prompt.startswith(AUTHORED_SAFE + "\n\n")
            tty.expect_idle()
            tty.send(b"/save\r")
            tty.expect(f"Saved session as '{LABEL}'.")
            expected = (sessions, turns + [(number, 2, AUTHORED_SAFE, "Second privacy fixture reply", [])],
                        [(number, LABEL)])
            assert saved(fixture.db) == expected
            reject_name(tty, f"notes Bearer {EXPLICIT_CANARY}", fixture.db)
            reject_name(tty, f"notes Password : {EXPLICIT_CANARY}", fixture.db)
            tty.send(b"/quit\r")

        with fixture.launch() as tty:
            tty.expect_idle()
            tty.send(b"/resume\r")
            tty.expect(f"#{number} {LABEL}")
            assert not any(mark.lower() in tty.screen().lower()
                           for mark in (FILE, BODY, PROMPT_CANARY, EXPLICIT_CANARY))
            tty.send(b"\r")
            tty.expect(f"Resumed session #{number}")
            tty.send(b"/save\r")
            tty.expect(f"Saved session as '{LABEL}'.")
            assert saved(fixture.db) == expected
            tty.send(b"/quit\r")

        no_next_request(fixture, 2)
        raw = fixture.db.read_bytes().lower()
        for mark in (FILE, BODY, PROMPT_CANARY, EXPLICIT_CANARY):
            assert mark.lower().encode() not in raw, "canary found in session store"


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: python3 -B tests/chat/test_session_save_privacy.py ./term-llm")
    with tempfile.TemporaryDirectory(prefix="blood-save-privacy-") as tmp:
        label_privacy(Path(sys.argv[1]).resolve(strict=True), Path(tmp).resolve())
    print("OK: /save skips redacted input and attachments, rejects credential labels, and resumes safely")

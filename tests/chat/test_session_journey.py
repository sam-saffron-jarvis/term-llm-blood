#!/usr/bin/env python3
"""Exercise real Blood chat through the offline PTY, including a restart."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
from time import monotonic

from chat_session_fixture import OfflineChat


UP = b"\x1b[A"
DOWN = b"\x1b[B"
LEFT = b"\x1b[D"
ESC = b"\x1b"
TOOL = "read_file"
SOURCE = "orchard-probe.txt"
RECEIPT = "Orchard read receipt"
CANCEL_SOURCE = "harbor-probe.txt"
CANCEL_RECEIPT = "Harbor read receipt"
INITIAL_PROMPT = "Read file\nShow café notes"
INITIAL_REPLY = "Orchard reply recorded"
CANCEL_PROMPT = INITIAL_PROMPT + " for the harbor"
PARTIAL = "Interrupted reply fragment"
FRESH = "Start a fresh explanation"
FRESH_REPLY = "Fresh explanation recorded"
NAME = "Orchard-Journey"


def check_dialogue(request, *dialogue):
    messages = request["messages"]
    actual = [(m["role"], m.get("content")) for m in messages
              if m["role"] not in ("system", "developer")]
    assert actual == list(dialogue), actual
    assert not any(m.get("tool_calls") or m.get("tool_call_id") for m in messages)


def check_read(request, followup, filename, receipt):
    names = [entry["function"]["name"] for entry in request.get("tools", [])]
    assert sorted(names) == ["manage_workspace", TOOL], names
    messages = followup["messages"]
    assert messages[:-2] == request["messages"], messages
    assistant, result = messages[-2:]
    assert assistant["role"] == "assistant" and result["role"] == "tool", messages
    call, = assistant["tool_calls"]
    assert call["function"]["name"] == TOOL, call
    assert json.loads(call["function"]["arguments"]) == {"path": filename}, call
    assert result["tool_call_id"] == call["id"], result
    assert receipt in result["content"], result
    assert receipt not in json.dumps(request), request


def saved(db):
    # Open read-only so an unexpected missing database cannot be created by the test.
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        sessions = conn.execute("SELECT number, id FROM sessions ORDER BY number").fetchall()
        turns = conn.execute(
            "SELECT s.number, u.sequence / 2 + 1, u.text_content, a.text_content, "
            "coalesce(mt.value, '[]') "
            "FROM sessions s "
            "JOIN messages u ON u.session_id = s.id AND u.role = 'user' "
            "JOIN messages a ON a.session_id = s.id AND a.sequence = u.sequence + 1 AND a.role = 'assistant' "
            "LEFT JOIN metadata mt ON mt.key = 'blood.tools.' || s.id || '.' || (u.sequence / 2 + 1) "
            "ORDER BY s.number, u.sequence"
        ).fetchall()
        names = conn.execute(
            "SELECT number, name FROM sessions WHERE coalesce(name, '') <> '' ORDER BY number"
        ).fetchall()
    return sessions, [(number, seq, user, answer, json.loads(tools))
                      for number, seq, user, answer, tools in turns], names


def wait_request(fixture, tty, index):
    # The completion popup redraws while typing. Drain the PTY while waiting
    # for HTTP so the writer cannot block before it reaches the provider.
    deadline = monotonic() + 8
    while len(fixture.requests) <= index and monotonic() < deadline:
        tty.read(.05)
    if len(fixture.requests) <= index:
        raise AssertionError((f"inference {index} did not arrive", tty.screen()))
    return fixture.wait_request(index)


def no_next_request(fixture, index):
    # Called after chat exits; a recorded request returns immediately.
    try:
        extra = fixture.wait_request(index, timeout=0.25)
    except TimeoutError:
        return
    raise AssertionError(("unexpected inference POST", index, extra))


def inspect_read(tty, filename, receipt):
    tty.send(b"\x0f")
    tty.expect("Inspector")
    assert receipt not in tty.screen(), tty.screen()
    tty.send(b"\x05G")
    tty.expect("Tool Trace")
    tty.expect(filename)
    tty.expect(receipt)
    tty.send(b"q")


def journey(binary, root):
    with OfflineChat(binary, root, rows=24, cols=80) as fixture:
        for filename, receipt in ((SOURCE, RECEIPT), (CANCEL_SOURCE, CANCEL_RECEIPT)):
            (fixture.cwd / filename).write_text(receipt + "\n", encoding="utf-8")
        fixture.tool(TOOL, {"path": SOURCE})
        fixture.reply(INITIAL_REPLY)

        with fixture.launch("--no-search", "--tools", TOOL) as tty:
            tty.expect_idle()
            assert not fixture.db.exists(), "clean chat created a session before any turn"
            tty.send(b"/save\r")
            tty.expect("No active saved session.")
            assert not fixture.db.exists() and not fixture.requests
            # LF inserts a true newline. Up moves to the first visual row and
            # Delete removes the extra character without submitting the draft.
            tty.send("Read Xfile\nShow café notes".encode())
            tty.expect("Show café notes")
            tty.resize(30, 96)
            tty.send(UP + b"\x01" + b"\x1b[C" * 5 + b"\x1b[3~")
            tty.expect("Read file")
            tty.send(b"\r")
            request = fixture.wait_request(0)
            check_dialogue(request, ("user", INITIAL_PROMPT))
            check_read(request, fixture.wait_request(1), SOURCE, RECEIPT)
            tty.expect(INITIAL_REPLY)
            tty.expect_idle()
            sessions, first_turns, names = saved(fixture.db)
            (number, _), = sessions
            assert first_turns == [(number, 1, INITIAL_PROMPT, INITIAL_REPLY, [TOOL])], first_turns
            assert names == [], names

            inspect_read(tty, SOURCE, RECEIPT)
            tty.expect_idle()
            tty.send(b"/save\r")
            auto = "read-file-show-caf-notes"
            tty.expect(f"Saved session as '{auto}'.")
            assert saved(fixture.db) == (sessions, first_turns, [(number, auto)])
            tty.send(b"/save " + ("é" * 128 + "X").encode() + b"\r")
            tty.expect("Invalid session name.")
            assert saved(fixture.db) == (sessions, first_turns, [(number, auto)])
            # Go handlers_completion.go displays matches while typing. Esc
            # hides the popup without deleting the draft; Tab fills a choice
            # without executing it.
            tty.send(b"/S")
            tty.expect("Save session with a name")
            assert saved(fixture.db) == (sessions, first_turns, [(number, auto)])
            tty.send(ESC)
            tty.expect("/S")
            tty.send(b"\x7f\x7f/Sa\t")
            tty.expect("/save")
            assert "Saved session as" not in tty.screen(), tty.screen()
            tty.send(b" Orchard Journey\r")
            tty.expect(f"Saved session as '{NAME}'.")
            assert saved(fixture.db) == (sessions, first_turns, [(number, NAME)])
            tty.send(b"/quit\r")

        no_next_request(fixture, 2)
        fixture.tool(TOOL, {"path": CANCEL_SOURCE})
        fixture.stall(PARTIAL)
        fixture.reply(FRESH_REPLY)

        with fixture.launch("--no-search", "--tools", TOOL) as tty:
            tty.expect_idle()
            tty.send(b"/resume\r")
            tty.expect("Saved sessions")
            tty.expect(f"#{number} {NAME}")
            tty.send(b"i")
            tty.expect(f"Session preview #{number}")
            tty.expect(f"Tools: {TOOL}")
            preview = tty.screen()
            assert INITIAL_REPLY in preview, preview
            assert not any(mark in preview for mark in (SOURCE, RECEIPT, "Tool Trace")), preview
            tty.send(b"\r")
            tty.expect(f"Resumed session #{number}")

            # Recall from a fresh process with a cursor in the middle of a draft.
            # Inserting '_' after Down proves the cursor, not just text, returns.
            tty.send(b"draftXQ" + LEFT + UP)
            tty.expect("Show café notes")
            tty.send(DOWN + b"_")
            tty.expect("draftX_Q")
            tty.send(ESC)
            tty.expect("Type a message")
            tty.send(UP)
            tty.expect("Show café notes")
            tty.send(b" for the harbor\r")
            stalled = wait_request(fixture, tty, 2)
            check_dialogue(stalled, ("user", INITIAL_PROMPT), ("assistant", INITIAL_REPLY),
                           ("user", CANCEL_PROMPT))
            interrupted = fixture.wait_request(3)
            check_read(stalled, interrupted, CANCEL_SOURCE, CANCEL_RECEIPT)
            tty.expect(PARTIAL)
            tty.send(FRESH.encode())
            tty.expect(FRESH)
            tty.send(b"\x03")
            tty.expect("Cancelled")
            assert saved(fixture.db) == (sessions, first_turns, [(number, NAME)])
            inspect_read(tty, CANCEL_SOURCE, CANCEL_RECEIPT)
            tty.expect(FRESH)
            tty.send(b"\r")
            final = wait_request(fixture, tty, 4)
            # The tool round completed before cancellation. Keep its paired
            # call/result in context without re-executing it or committing a
            # successful user-visible turn for the interrupted response.
            assert final["messages"] == interrupted["messages"] + [
                {"role": "user", "content": FRESH},
            ], final
            for request in (stalled, final):
                wire = json.dumps(request)
                assert all(mark not in wire for mark in (SOURCE, RECEIPT, NAME, PARTIAL)), wire
            assert "draftX" not in json.dumps(final), final
            tty.expect(FRESH_REPLY)
            tty.expect_idle()
            assert saved(fixture.db) == (
                sessions, first_turns + [(number, 2, FRESH, FRESH_REPLY, [])], [(number, NAME)])

            output = fixture.cwd / "journey.md"
            occupied = fixture.cwd / "occupied.md"
            occupied.write_bytes(b"do not overwrite\n")
            tty.send(b"/export journey.md\r")
            tty.expect("Exported conversation")
            original = output.read_bytes()
            export = original.decode("utf-8")
            assert stat.S_IMODE(output.stat().st_mode) == 0o600
            for text in (INITIAL_PROMPT, INITIAL_REPLY, FRESH, FRESH_REPLY):
                assert text in export, export
            assert "(failed)" in export and PARTIAL in export, export
            assert all(mark not in export for mark in (SOURCE, RECEIPT, CANCEL_SOURCE,
                                                        CANCEL_RECEIPT, "Tool Trace", "draftX")), export
            tty.send(b"/export occupied.md\r")
            tty.expect("Export destination already exists")
            assert occupied.read_bytes() == b"do not overwrite\n"
            assert output.read_bytes() == original
            tty.send(b"/quit\r")

        no_next_request(fixture, 5)
        assert (fixture.cwd / SOURCE).read_bytes() == (RECEIPT + "\n").encode()
        assert (fixture.cwd / CANCEL_SOURCE).read_bytes() == (CANCEL_RECEIPT + "\n").encode()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: test_session_journey.py ./term-llm")
    with tempfile.TemporaryDirectory(prefix="blood-journey-") as tmp:
        journey(Path(sys.argv[1]).resolve(strict=True), Path(tmp).resolve())
    print("OK: multiline edit, inspected reads, named resume, recall, cancel, recovery and safe export")

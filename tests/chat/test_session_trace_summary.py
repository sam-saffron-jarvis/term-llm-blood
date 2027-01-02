#!/usr/bin/env python3
"""Live trace vs. saved-session trace summary and replay/export privacy.

Usage: python3 -B tests/chat/test_session_trace_summary.py ./term-llm

The real chat executable runs under a PTY with only the explicitly selected,
scoped read_file tool enabled against a synthetic loopback server and a
synthetic workspace file. The completed tool turn must show the full local
trace in the existing live Inspector, persist only the recorded tool name,
show only that name in the resumed /resume browser preview, and keep the
synthetic result payload out of later provider history and /export.
No child agent or real model endpoint is launched.
"""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile

from chat_driver import Chat


CALL_ID = "trace-read-1"
TOOL = "read_file"
INPUT_FILE = "trace-input.txt"
RESULT_CANARY = "TRACE_RESULT_CANARY_7c4e"
SECOND_CANARY = "TRACE_LINE_TWO_CANARY_9a2f"
FILE_BODY = f"{RESULT_CANARY}\n{SECOND_CANARY}\n"
PROMPT = "Read the synthetic trace fixture once, then report."
FINAL_REPLY = "The trace fixture was read; this visible reply is saved."
NEXT_PROMPT = "Continue after the saved tool turn."
NEXT_REPLY = "Resumed continuation completed without the file payload."
PRIVATE_MARKS = (
    RESULT_CANARY,
    SECOND_CANARY,
    INPUT_FILE,
    "Tool Trace",
    "| Output:",
)


def dialogue(request):
    messages = request.get("messages", [])
    assert all(m.get("role") in ("system", "user", "assistant")
               for m in messages), messages
    assert not any(m.get("tool_calls") or m.get("tool_call_id")
                   for m in messages), messages
    return [(m.get("role"), m.get("content")) for m in messages
            if m.get("role") in ("user", "assistant")]


def check_tool_round(initial, followup):
    offered = [entry["function"]["name"] for entry in initial.get("tools", [])]
    assert sorted(offered) == sorted([TOOL, "manage_workspace"]), offered
    assert dialogue(initial) == [("user", PROMPT)], initial.get("messages")
    initial_wire = json.dumps(initial, ensure_ascii=False)
    for mark in PRIVATE_MARKS:
        assert mark not in initial_wire, (mark, initial_wire)

    messages = followup.get("messages", [])
    assert messages[:-2] == initial["messages"], messages
    assistant, result = messages[-2:]
    assert assistant.get("role") == "assistant" and result.get("role") == "tool", messages
    call, = assistant.get("tool_calls", [])
    assert call.get("id") == CALL_ID, call
    assert call.get("type") == "function", call
    assert call.get("function", {}).get("name") == TOOL, call
    assert json.loads(call["function"]["arguments"]) == {"path": INPUT_FILE}, call
    assert result.get("tool_call_id") == CALL_ID, result
    content = result.get("content", "")
    assert "1: " + RESULT_CANARY in content, content
    assert "2: " + SECOND_CANARY in content, content


def inspect_live_trace(tty):
    opened = len(tty.text)
    tty.send(b"\x0f")  # Ctrl+O: open the existing Inspector.
    tty.expect("Inspector")
    tty.send(b"\x05G")  # Ctrl+E expands traces; G reaches the last row.
    tty.expect("Tool Trace")
    tty.expect(f"{TOOL} |")
    tty.expect(INPUT_FILE)
    tty.expect("Output:")
    tty.expect(RESULT_CANARY)
    tty.expect(SECOND_CANARY)
    panel = tty.text[opened:]
    for mark in (f"{TOOL} |", INPUT_FILE, "Output:", RESULT_CANARY, SECOND_CANARY):
        assert mark in panel, (mark, panel[-2000:])
    tty.send(b"q")
    tty.expect_idle()


def inspect_resumed_preview(tty):
    start = len(tty.text)
    tty.send(b"/resume\r")
    tty.expect("Saved sessions")
    tty.expect("> #1")
    tty.send(b"i")
    tty.expect("Session preview #1")
    tty.expect(f"Tools: {TOOL}")
    panel = tty.text[start:]
    assert PROMPT in panel and FINAL_REPLY in panel, panel[-2000:]
    tool_lines = [line.strip() for line in panel.splitlines() if "Tools:" in line]
    assert tool_lines == [f"Tools: {TOOL}"], tool_lines
    for mark in PRIVATE_MARKS:
        assert mark not in panel, (mark, panel[-2000:])
    tty.send(b"q")
    tty.expect("Saved sessions")
    tty.send(b"q")
    tty.expect_idle()


def stored_turns(db):
    uri = db.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        sessions = conn.execute(
            "SELECT number, id FROM sessions ORDER BY number"
        ).fetchall()
        turns = conn.execute(
            "SELECT s.number, u.sequence / 2 + 1, u.text_content, a.text_content, "
            "coalesce(mt.value, '[]') "
            "FROM sessions s "
            "JOIN messages u ON u.session_id = s.id AND u.role = 'user' "
            "JOIN messages a ON a.session_id = s.id AND a.sequence = u.sequence + 1 AND a.role = 'assistant' "
            "LEFT JOIN metadata mt ON mt.key = 'blood.tools.' || s.id || '.' || (u.sequence / 2 + 1) "
            "ORDER BY s.number, u.sequence"
        ).fetchall()
    return sessions, [
        (number, seq, user, answer, json.loads(tools))
        for number, seq, user, answer, tools in turns
    ]


def main():
    binary = Path(sys.argv[1]).resolve(strict=True)
    assert binary.is_file(), binary
    with tempfile.TemporaryDirectory(prefix="trace-summary-") as tmp:
        store = Path(tmp)
        db = store / "sessions.db"
        export_path = store / "trace-export.md"

        with Chat(
            args=("--session-db", str(db), "--no-search", "--tools", TOOL),
            turns=[
                {"calls": [(CALL_ID, TOOL, {"path": INPUT_FILE})]},
                [FINAL_REPLY],
            ],
            start=.02,
            gap=0,
            cols=130,
            rows=40,
        ) as live:
            (live.root / INPUT_FILE).write_text(FILE_BODY, encoding="utf-8")
            live.send(PROMPT + "\r")
            live.expect(FINAL_REPLY, timeout=10)
            live.expect_idle(timeout=10)
            assert "Allow read_file?" not in live.text, live.text[-900:]
            assert len(live.requests) == 2, live.requests
            check_tool_round(live.requests[0], live.requests[1])

            inspect_live_trace(live)
            assert len(live.requests) == 2, ("Inspector sent a request", live.requests)
            assert live.quit() == 0, live.text[-900:]

        sessions, turns = stored_turns(db)
        assert len(sessions) == 1, sessions
        number, session_id = sessions[0]
        assert number == 1 and session_id, sessions
        assert turns == [(number, 1, PROMPT, FINAL_REPLY, [TOOL])], turns
        first_db = db.read_bytes()
        for mark in PRIVATE_MARKS:
            assert mark.encode("utf-8") not in first_db, mark

        with Chat(
            args=("--session-db", str(db), f"--resume={session_id}", "--no-search", "--tools", TOOL),
            turns=[[NEXT_REPLY]],
            start=.02,
            gap=0,
            cols=130,
            rows=40,
        ) as resumed:
            resumed.expect(PROMPT, timeout=10)
            resumed.expect(FINAL_REPLY, timeout=10)
            resumed.expect_idle(timeout=10)
            assert len(resumed.requests) == 0, ("resume sent a request", resumed.requests)

            inspect_resumed_preview(resumed)
            assert len(resumed.requests) == 0, resumed.requests
            for mark in PRIVATE_MARKS:
                assert mark not in resumed.text, (mark, resumed.text[-2000:])

            resumed.send(NEXT_PROMPT + "\r")
            resumed.expect(NEXT_REPLY, timeout=10)
            resumed.expect_idle(timeout=10)
            assert len(resumed.requests) == 1, resumed.requests
            later = resumed.requests[0]
            assert dialogue(later) == [
                ("user", PROMPT),
                ("assistant", FINAL_REPLY),
                ("user", NEXT_PROMPT),
            ], later.get("messages")
            later_wire = json.dumps(later, ensure_ascii=False)
            for mark in PRIVATE_MARKS:
                assert mark not in later_wire, (mark, later_wire)

            resumed.send(f"/export {export_path}\r")
            resumed.expect("Exported conversation", timeout=10)
            exported = export_path.read_text(encoding="utf-8")
            expected = (
                "# Chat Export\n\n"
                f"## User\n\n{PROMPT}\n\n"
                f"## Assistant\n\n{FINAL_REPLY}\n\n"
                f"## User\n\n{NEXT_PROMPT}\n\n"
                f"## Assistant\n\n{NEXT_REPLY}\n\n"
            )
            assert exported == expected, (exported, expected)
            for mark in PRIVATE_MARKS:
                assert mark not in exported, (mark, exported)
            for mark in PRIVATE_MARKS:
                assert mark not in resumed.text, (mark, resumed.text[-2000:])
            assert resumed.quit() == 0, resumed.text[-900:]

        sessions_after, turns_after = stored_turns(db)
        assert sessions_after == sessions, (sessions_after, sessions)
        assert turns_after == [
            (number, 1, PROMPT, FINAL_REPLY, [TOOL]),
            (number, 2, NEXT_PROMPT, NEXT_REPLY, []),
        ], turns_after
        final_db = db.read_bytes()
        for mark in PRIVATE_MARKS:
            assert mark.encode("utf-8") not in final_db, mark


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1].startswith("-"):
        sys.exit(f"Usage: python3 -B {sys.argv[0]} ./term-llm")
    main()
    print("OK: live Inspector shows the local trace; resumed preview, later "
          "provider history and export keep only recorded tool names")

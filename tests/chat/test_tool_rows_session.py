#!/usr/bin/env python3
"""Temporary session + PTY: the tool path is visible live but not saved or replayed.

Usage: python3 -B tests/chat/test_tool_rows_session.py /absolute/path/to/term-llm
"""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from chat_session_fixture import OfflineChat


TOOL = "write_file"
TARGET = "session-effect.txt"
CONTENT = "Synthetic effect content written once.\n"
PROMPT = "Write the synthetic effect file once, then answer."
ANSWER = "The synthetic effect was written once."
FOLLOW_PROMPT = "Continue after restart without touching the file."
FOLLOW_ANSWER = "Resumed answer with no tool replay."
ROWS, COLS = 30, 120


def stored(db):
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


def dialogue(request):
    messages = request.get("messages", [])
    assert all(m.get("role") in ("system", "developer", "user", "assistant")
               for m in messages), messages
    assert not any(m.get("tool_calls") or m.get("tool_call_id")
                   for m in messages), messages
    return [(m.get("role"), m.get("content")) for m in messages
            if m.get("role") in ("user", "assistant")]


def no_request(fixture, index):
    try:
        extra = fixture.wait_request(index, timeout=0.25)
    except TimeoutError:
        return
    raise AssertionError(("unexpected inference POST", index, extra))


def check(binary, root):
    with OfflineChat(binary, root, rows=ROWS, cols=COLS) as fixture:
        target = fixture.cwd / TARGET
        assert not target.exists()
        fixture.tool(TOOL, {"path": TARGET, "content": CONTENT})
        fixture.reply(ANSWER)

        with fixture.launch("--approval", "prompt", "--tools", TOOL) as tty:
            tty.expect_idle(timeout=8)
            tty.send((PROMPT + "\r").encode())
            tty.expect("Allow write_file?", timeout=8)
            tty.expect("y/n", timeout=8)
            assert not target.exists()
            tty.send(b"y")
            tty.expect(ANSWER, timeout=10)
            tty.expect_idle(timeout=10)
            assert len(fixture.requests) == 2, fixture.requests
            assert target.read_text(encoding="utf-8") == CONTENT

            # Final rendered screen (not stale raw bytes): path in the live row.
            screen = tty.screen()
            assert "Allow write_file?" not in screen and "Arguments:" not in screen, screen
            rows = [line for line in screen.splitlines() if TARGET in line]
            assert rows and any(TOOL in line for line in rows), screen

            chat_export = fixture.cwd / "chat-export.md"
            tty.send(b"/export chat-export.md\r")
            tty.expect("Exported conversation", timeout=10)
            exported = chat_export.read_text(encoding="utf-8")
            assert PROMPT in exported and ANSWER in exported, exported
            assert TARGET not in exported, exported
            tty.send(b"/quit\r")

        no_request(fixture, 2)
        sessions, turns = stored(fixture.db)
        assert len(sessions) == 1, sessions
        number, session_id = sessions[0]
        assert number == 1 and session_id, sessions
        assert turns == [(number, 1, PROMPT, ANSWER, [TOOL])], turns
        for _, _, user, answer, _ in turns:
            assert TARGET not in user and TARGET not in answer, (user, answer)
        assert TARGET.encode("utf-8") not in fixture.db.read_bytes()

        session_export = root / "session-export.md"
        proc = subprocess.run(
            [str(binary), "--session-db", str(fixture.db), "sessions", "export",
             f"#{number}", str(session_export)],
            cwd=str(fixture.cwd), env=fixture.env,
            stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        assert proc.returncode == 0 and proc.stderr == b"", proc.stderr
        exported = session_export.read_text(encoding="utf-8")
        assert PROMPT in exported and ANSWER in exported, exported
        assert TARGET not in exported, exported

        # Resume must not replay the saved write or re-send its call data.
        target.unlink()
        fixture.reply(FOLLOW_ANSWER)
        with fixture.launch("--approval", "prompt", f"--resume={session_id}", "--tools", TOOL) as tty:
            tty.expect(PROMPT, timeout=10)
            tty.expect(ANSWER, timeout=10)
            tty.expect_idle(timeout=10)
            assert len(fixture.requests) == 2, ("resume replayed a request", fixture.requests[2:])
            assert not target.exists()
            assert TARGET not in tty.screen(), tty.screen()

            tty.send((FOLLOW_PROMPT + "\r").encode())
            tty.expect(FOLLOW_ANSWER, timeout=10)
            tty.expect_idle(timeout=10)
            request = fixture.wait_request(2)
            assert dialogue(request) == [
                ("user", PROMPT),
                ("assistant", ANSWER),
                ("user", FOLLOW_PROMPT),
            ], request.get("messages")
            wire = json.dumps(request, ensure_ascii=False)
            assert TARGET not in wire, wire
            assert CONTENT.strip() not in wire, wire
            assert not target.exists()
            tty.send(b"/quit\r")

        assert len(fixture.requests) == 3, fixture.requests
        no_request(fixture, 3)
        assert not target.exists()
        sessions_after, turns_after = stored(fixture.db)
        assert sessions_after == sessions, (sessions_after, sessions)
        assert turns_after == [
            (number, 1, PROMPT, ANSWER, [TOOL]),
            (number, 2, FOLLOW_PROMPT, FOLLOW_ANSWER, []),
        ], turns_after
        assert TARGET.encode("utf-8") not in fixture.db.read_bytes()


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f"Usage: python3 -B {sys.argv[0]} /absolute/path/to/term-llm")
    binary = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="session-") as tmp:
        check(binary, Path(tmp).resolve())


if __name__ == "__main__":
    main()
    print("OK: live tool path stays out of saved message text, exports and resumed replay")

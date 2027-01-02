#!/usr/bin/env python3
"""Session slash controls through the native chat PTY and disposable history."""

import json
import sqlite3
import stat
from contextlib import closing

from chat_driver import Chat


def db_rows(path, query):
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        return db.execute(query).fetchall()


def send_turn(chat, prompt, reply):
    chat.send(prompt + "\r")
    chat.expect(reply)
    chat.expect_idle()


def session_journey():
    short = "Orchard Permit Plan"
    generated = json.dumps(dict(short_title=short,
                                long_title="Prepare the orchard permit application before autumn",
                                confidence=.95))
    with Chat(args=("--session-db", "session.db"), cols=112, gap=0,
              config_suffix="    fast_model: title-fixture\n",
              turns=[["Orchard answer one"], [generated], ["Not a usable title"], ["Harbor answer two"]]) as chat:
        db = chat.root / "session.db"
        chat.send("/export\r")
        chat.expect("No messages to export")
        send_turn(chat, "Plan orchard permits", "Orchard answer one")

        chat.send("/tit Early   Orchard Notes\r")
        chat.expect("Session title set to 'Early   Orchard Notes'")
        assert db_rows(db, "select name from sessions where coalesce(name,'')<>''") == [("Early   Orchard Notes",)]
        chat.send("/save Orchard Notes\r")
        chat.expect("Saved session as 'Orchard-Notes'")
        assert db_rows(db, "select name from sessions where coalesce(name,'')<>''") == [("Orchard-Notes",)]

        chat.send("/autotitle\r")
        chat.expect(f"Updated title: {short}")
        auxiliary = chat.requests[-1]
        assert auxiliary["model"] == "title-fixture", auxiliary
        assert "tools" not in auxiliary or not auxiliary["tools"], auxiliary
        assert "User: Plan orchard permits" in auxiliary["messages"][-1]["content"], auxiliary
        assert db_rows(db, "select name from sessions where coalesce(name,'')<>''") == [(short,)]
        chat.send("/autotitle\r")
        chat.expect("Title generation failed")
        assert db_rows(db, "select name from sessions where coalesce(name,'')<>''") == [(short,)]
        assert db_rows(db, "select sequence/2+1 from messages where role='user'") == [(1,)]

        chat.send("/export\r")
        chat.expect("Exported conversation to chat-export-")
        files = list(chat.root.glob("chat-export-*.md"))
        assert len(files) == 1, files
        exported = files[0].read_text()
        assert "Plan orchard permits" in exported and "Orchard answer one" in exported, exported
        assert "short_title" not in exported and "Not a usable title" not in exported, exported
        assert stat.S_IMODE(files[0].stat().st_mode) == 0o600
        chat.send(f"/export {files[0].name}\r")
        chat.expect("Export destination already exists")
        assert files[0].read_text() == exported

        chat.send("/n\r")
        chat.expect("Started a new session.")
        send_turn(chat, "Renew harbor permits", "Harbor answer two")
        assert [m["content"] for m in chat.requests[-1]["messages"] if m["role"] == "user"] == ["Renew harbor permits"]
        chat.send("/clear\r")
        chat.expect("Started a new session.")
        assert db_rows(db, "select s.number,m.sequence/2+1 from messages m join sessions s on s.id=m.session_id "
                       "where m.role='user' order by s.number") == [(1, 1), (2, 1)]

        chat.send("/r #1 ignored\r")
        chat.expect("Resumed session #1")
        chat.send("/tree\r")
        chat.expect("Branch #1")
        chat.expect("Turn 1")
        chat.send("\x1b[C")
        chat.expect("Assistant: Orchard answer one")
        chat.send("\x14")
        chat.expect("No tool calls")
        chat.send("\x1b[D\t")
        chat.expect("Branched through turn 1")
        edges = db_rows(db, "select p.number,c.number,b.fork_after_sequence from session_branches b "
                       "join sessions c on c.id=b.child_session_id join sessions p on p.id=b.parent_session_id")
        assert edges == [(1, 3, 1)], edges
        chat.send("/tree\r")
        chat.expect("Existing paths")
        chat.expect("#1 Orchard Permit Plan")
        chat.expect("#3 Plan orchard permits")
        chat.send("k\r")
        chat.expect("Resumed session #1")

        chat.send("/resume\r")
        chat.expect("Saved sessions")
        chat.send("s")
        chat.expect("oldest")
        chat.send("f")
        chat.expect("active")
        chat.send("d")
        chat.expect("Saved sessions are kept")
        chat.send("i")
        chat.expect("Session preview #1")
        chat.send("q")
        chat.expect("Saved sessions")
        chat.send("q")
        assert db_rows(db, "select count(*) from messages where role='user'") == [(3,)]
        assert len(chat.requests) == 4, chat.requests
        assert chat.quit() == 0


def failed_save_keeps_live_turn():
    with Chat(args=("--session-db", "session.db"), cols=112, gap=0,
              turns=[["First stored answer"], ["Second live answer"]]) as chat:
        db = chat.root / "session.db"
        send_turn(chat, "Stored question", "First stored answer")
        chat.send("Draft awaiting a decision")
        chat.expect("Draft awaiting a decision")
        chat.send("\x0e")  # Ctrl+N must not discard the composer or switch transcripts.
        chat.expect("Draft kept")
        chat.send(" now")
        chat.expect("Draft awaiting a decision now")
        assert len(chat.requests) == 1
        assert db_rows(db, "select count(*) from messages where role='user'") == [(1,)]
        chat.send("\x1b")
        chat.expect("Type a message")
        original = chat.root / "moved.db"
        db.rename(original)  # the current session no longer exists at the configured path
        send_turn(chat, "Unsaved question", "Second live answer")
        chat.send("/clear\r")
        chat.expect("A turn is not saved")
        assert not db.exists()
        assert db_rows(original, "select count(*) from messages where role='user'") == [(1,)]
        chat.send("/export recovery.md\r")
        chat.expect("Exported conversation")
        recovered = (chat.root / "recovery.md").read_text()
        assert "First stored answer" in recovered and "Second live answer" in recovered, recovered
        assert len(chat.requests) == 2
        assert chat.quit() == 0


if __name__ == "__main__":
    session_journey()
    failed_save_keeps_live_turn()
    print("OK: titles, tool-less autotitle, private export, fresh sessions, browser, and transactional branch lineage")

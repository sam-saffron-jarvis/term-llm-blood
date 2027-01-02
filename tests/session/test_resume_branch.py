#!/usr/bin/env python3
"""Branch through an older completed turn; cancel and lock failures write nothing."""

import sqlite3
from contextlib import closing

from chatgpt_driver import GPT
from test_resume_browser import ask, assert_dialogue, chat_for
from test_resume_chat_start import list_rows, show_detail


def main():
    q1, a1 = "Anchor question", "Anchor reply"
    q2, a2 = "Excluded later question", "Excluded later reply"
    q3, a3 = "Branch follow-up", "Branch answer"
    system = "Branch launch system"
    with GPT() as gpt:
        db = gpt.root / "branch.db"
        gpt.turns = [a1, a2, a3]
        ask(gpt, db, q1, a1)
        ask(gpt, db, q2, a2, "-r=#1")
        original = show_detail(gpt, db, "#1")
        original_id = original["session"]["id"]
        snapshot = db.read_bytes()
        with chat_for(gpt, db, "--resume=#1", "-m", system) as chat:
            chat.expect_idle()
            gets = gpt.gets
            chat.send("/tree\r")
            chat.expect("Branch #1")
            chat.expect("> Turn 2")
            chat.send("q")
            chat.expect_idle()
            assert db.read_bytes() == snapshot and len(gpt.requests) == 2

            chat.send("/tree\r")
            chat.expect("> Turn 2")
            chat.send("k")
            chat.expect("> Turn 1")
            with closing(sqlite3.connect(db)) as lock:
                lock.execute("BEGIN IMMEDIATE")
                chat.send("\r")
                chat.expect("session storage unavailable", timeout=10)
                lock.rollback()
            assert db.read_bytes() == snapshot and len(gpt.requests) == 2
            assert list_rows(gpt, db)[1] == [(1, original_id)]

            chat.send("\r")
            chat.expect("Branched through turn 1")
            assert len(gpt.requests) == 2 and gpt.gets == gets
            assert show_detail(gpt, db, original_id) == original
            child = show_detail(gpt, db, "#2")
            child_meta = child["session"]
            assert child_meta["number"] == 2 and child_meta["id"] != original_id
            assert child_meta["mode"] == "chat"
            assert child_meta["provider"] == original["session"]["provider"]
            assert child_meta["model"] == original["session"]["model"]
            assert child_meta["user_turns"] == 1
            assert child["messages"] == original["messages"][:2]

            chat.send(q3 + "\r")
            chat.expect(a3)
            chat.expect_idle()
            assert len(gpt.requests) == 3
            assert_dialogue(gpt.requests[-1], [("developer", system), ("user", q1),
                            ("assistant", a1), ("user", q3)])
            assert chat.quit() == 0

        assert show_detail(gpt, db, original_id) == original
        after = show_detail(gpt, db, child_meta["id"])
        assert after["session"]["user_turns"] == 2
        assert after["messages"][:2] == child["messages"]
        assert [m["text_content"] for m in after["messages"][-2:]] == [q3, a3]
        assert dict(list_rows(gpt, db)[1]) == {1: original_id, 2: child_meta["id"]}
        assert len(gpt.requests) == 3
    print("OK: branch cancellation and lock rollback, exact prefix, unchanged source, child-only append")


if __name__ == "__main__":
    main()

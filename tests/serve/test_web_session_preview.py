#!/usr/bin/env python3
"""The sidebar preview of a saved conversation: its latest reply, as plain text."""

from contextlib import closing
import json
import sqlite3
import sys

from web_chat_fixture import Chat

ACK = "I've reviewed the context summary. I'll continue from where we left off."


def main():
    with Chat(sys.argv[1]) as c:
        status, headers, body = c.send("private prompt")
        assert status == 200, (status, body)
        sid = headers["x-session-id"]
        path = f"/ui/v1/sessions/{sid}/transcript/preview"

        def excerpt():
            status, headers, body = c.w.request("GET", path)
            assert status == 200 and headers["cache-control"] == "no-store", (status, headers, body)
            found = json.loads(body)
            assert list(found) == ["excerpt"], found
            return found["excerpt"]

        first = excerpt()
        assert first and "private prompt" not in first, first

        database = next(c.w.home.rglob("sessions.db"))

        def add(role, parts, tail=False, text=None):
            if isinstance(parts, str):
                parts = [{"Type": "text", "Text": parts}]
            if text is None:
                text = "\n".join(part["Text"] for part in parts)
            with closing(sqlite3.connect(database)) as db, db:
                db.execute("INSERT INTO messages(session_id,role,parts,text_content,sequence,compaction_tail) "
                           "SELECT ?,?,?,?,max(sequence)+1,? FROM messages WHERE session_id=?",
                           (sid, role, json.dumps(parts), text, tail, sid))

        add("assistant", [{"Type": "text", "Text": " Visible\n reply", "ReasoningContent": "hidden reasoning"},
                          {"Type": "file", "Text": "attachment"}, {"Type": "text", "Text": "continued"}])
        add("assistant", ACK)
        add("assistant", "replayed text", tail=True)
        add("user", "another prompt")
        assert excerpt() == "Visible reply continued"
        add("assistant", "## Result\nThe **new** `preview` uses [plain text](https://example.org).\n```go\nreturn nil\n```")
        assert excerpt() == "Result: The new preview uses plain text. return nil"
        add("assistant", "界" * 220)
        assert excerpt() == "界" * 199 + "…"
        add("assistant", "a" * (300 << 10))
        assert excerpt() == ""
        # Only the last 64 rows are searched.
        for _ in range(64):
            add("user", "more")
        assert excerpt() == ""

        assert c.w.request("GET", "/ui/v1/sessions/missing/transcript/preview")[0] == 404
        assert c.w.request("POST", path, b"{}", {"Content-Type": "application/json"})[0] == 405
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("UPDATE sessions SET archived=1 WHERE id=?", (sid,))
        assert c.w.request("GET", path)[0] == 404
    print("OK: previews show only the latest visible reply text")


if __name__ == "__main__":
    main()

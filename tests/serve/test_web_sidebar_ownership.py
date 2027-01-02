#!/usr/bin/env python3
"""Sessions of other owners must not use up a pinned server's listing pages."""

from contextlib import closing
import sqlite3
import sys
from urllib.parse import quote

from web_agent_fixture import Fixture
from test_web_agent_controls import events, finish, json_request, start


def add_foreign(database, count):
    """Insert `count` newer sessions that belong to an unpinned server."""
    with closing(sqlite3.connect(database)) as db, db:
        for i in range(count):
            at = f"2099-01-01T00:{i // 60:02d}:{i % 60:02d}.000Z"
            db.execute(
                "INSERT INTO sessions(id,number,name,summary,provider,provider_key,model,mode,origin,"
                "archived,created_at,updated_at,last_message_at,status) "
                "VALUES(?,?,'Foreign','','ollama','ollama','tiny','chat','web',0,?,?,?,'active')",
                (f"foreign-{i}", 1000 + i, at, at, at),
            )


def main(binary):
    with Fixture(lambda _body, _index: "Reply.") as fx, fx.serve(binary) as server:
        own = []
        for text in ("First", "Second", "Third"):
            with start(server, text, agent=fx.agent, token=fx.token) as (_, response):
                own.append(response.headers["X-Session-ID"])
                finish(events(response), "response.completed")
        add_foreign(next(fx.root.rglob("sessions.db")), 120)
        own.reverse()

        def get(path):
            return json_request(server, "GET", path, token=fx.token)

        sidebar = get("/v1/sidebar")
        assert [row["id"] for row in sidebar["recent_sessions"]] == own, sidebar
        assert [row["id"] for row in get("/v1/sessions")["sessions"]] == own

        page = get("/v1/sessions?filter=sidebar&limit=2")
        assert [row["id"] for row in page["sessions"]] == own[:2] and page["next_cursor"], page
        rest = get("/v1/sessions?filter=sidebar&limit=2&cursor=" + quote(page["next_cursor"]))
        assert [row["id"] for row in rest["sessions"]] == own[2:] and not rest.get("next_cursor"), rest


if __name__ == "__main__":
    main(sys.argv[1])
    print("OK: listing pages count only the server's own sessions")

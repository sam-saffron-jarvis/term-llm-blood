#!/usr/bin/env python3
"""--sidebar-sessions flag, window.TERM_LLM_SIDEBAR_SESSIONS, and sidebar/category filters."""

from contextlib import closing
import json
import re
import sqlite3
import subprocess
import sys
import urllib.parse

from web_chat_fixture import Chat
from web_fixture import Web


def extract_sidebar_global(html):
    m = re.search(r"window\.TERM_LLM_SIDEBAR_SESSIONS=([^;]+);", html)
    assert m, f"missing TERM_LLM_SIDEBAR_SESSIONS in {html[:300]!r}"
    return json.loads(m.group(1))


def main():
    binary = sys.argv[1]

    # 1. Invalid --sidebar-sessions fails fast at CLI startup.
    bad = subprocess.run(
        [binary, "serve", "web", "--auth", "none", "--sidebar-sessions", "chat,bogus"],
        capture_output=True, text=True, check=False,
    )
    assert bad.returncode != 0, (bad.returncode, bad.stdout, bad.stderr)
    assert 'invalid --sidebar-sessions value "bogus"' in (bad.stderr + bad.stdout), (bad.stderr, bad.stdout)

    # 2. --sidebar-sessions injects normalized JSON into the HTML shell.
    with Web(binary, "--sidebar-sessions", "chat, web, chat") as w:
        st, _, html = w.get("/ui/")
        assert st == 200 and extract_sidebar_global(html.decode()) == ["chat", "web"]
    with Web(binary, "--sidebar-sessions=web,all,ask") as w:
        st, _, html = w.get("/ui/")
        assert st == 200 and extract_sidebar_global(html.decode()) == ["all"]

    # 3. /v1/sessions, /v1/sidebar, and /v1/sessions/status filtering & keyset paging.
    with Chat(binary) as c:
        st, _, html = c.w.get("/ui/")
        assert st == 200 and extract_sidebar_global(html.decode()) == ["all"]

        database = next(c.w.home.rglob("sessions.db"))
        with closing(sqlite3.connect(database)) as db, db:
            rows = [
                ("ask-1", 10, "ask", "tui", 0, "2026-01-01T09:00:00.000Z"),
                ("chat-1", 11, "chat", "web", 0, "2026-01-01T08:00:00.000Z"),
                ("ask-2", 12, "ask", "tui", 0, "2026-01-01T07:00:00.000Z"),
                ("chat-2", 13, "chat", "tui", 0, "2026-01-01T06:00:00.000Z"),
                ("exec-1", 14, "exec", "tui", 0, "2026-01-01T05:00:00.000Z"),
                ("chat-3", 15, "chat", "telegram", 0, "2026-01-01T04:00:00.000Z"),
                ("arch-web", 16, "chat", "web", 1, "2026-01-01T03:00:00.000Z"),
                ("arch-ask", 17, "ask", "tui", 1, "2026-01-01T02:00:00.000Z"),
            ]
            for sid, num, mode, origin, arch, ts in rows:
                db.execute(
                    "INSERT INTO sessions(id,number,name,summary,provider,provider_key,model,mode,origin,"
                    "archived,created_at,updated_at,last_message_at,status) "
                    "VALUES(?,?,?,?,?,'mock','tiny',?,?,?,?,?,?,'active')",
                    (sid, num, sid, sid, "mock", mode, origin, arch, ts, ts, ts),
                )

        def get_json(path, expected=200):
            st, _, raw = c.w.request("GET", "/ui" + path)
            assert st == expected, (path, st, raw)
            return json.loads(raw)

        # filter=sidebar fills pages with sidebar-visible rows and paginates via next_cursor.
        p1 = get_json("/v1/sessions?filter=sidebar&limit=2")
        assert [r["id"] for r in p1["sessions"]] == ["chat-1", "chat-2"], p1
        assert p1.get("next_cursor"), p1
        p2 = get_json("/v1/sessions?filter=sidebar&limit=2&cursor=" + urllib.parse.quote(p1["next_cursor"]))
        assert [r["id"] for r in p2["sessions"]] == ["chat-3"], p2
        assert not p2.get("next_cursor"), p2

        # include_archived composes with filter=sidebar.
        arch_page = get_json("/v1/sessions?filter=sidebar&include_archived=1&limit=10")
        assert [r["id"] for r in arch_page["sessions"]] == ["chat-1", "chat-2", "chat-3", "arch-web"], arch_page

        # Without filter=sidebar, or with unknown filter, terminal runs appear.
        assert [r["id"] for r in get_json("/v1/sessions?limit=2")["sessions"]] == ["ask-1", "chat-1"]
        assert [r["id"] for r in get_json("/v1/sessions?filter=bogus&limit=2")["sessions"]] == ["ask-1", "chat-1"]

        # Category filters on /v1/sessions.
        assert [r["id"] for r in get_json("/v1/sessions?categories=web")["sessions"]] == ["chat-1"]
        assert [r["id"] for r in get_json("/v1/sessions?categories=web&include_archived=1")["sessions"]] == ["chat-1", "arch-web"]
        assert [r["id"] for r in get_json("/v1/sessions?categories=chat,exec")["sessions"]] == ["chat-2", "exec-1"]
        assert [r["id"] for r in get_json("/v1/sessions?categories=ask")["sessions"]] == ["ask-1", "ask-2"]
        get_json("/v1/sessions?categories=nope", expected=400)
        get_json("/v1/sessions?scope=all&project_id=p1", expected=400)
        get_json("/v1/sessions?scope=bad", expected=400)
        get_json("/v1/sessions?cursor=not-a-valid-cursor", expected=400)

        # /v1/sidebar filter=sidebar & include_archived_sessions.
        sb = get_json("/v1/sidebar?filter=sidebar&include_archived_sessions=0")
        assert [r["id"] for r in sb["recent_sessions"]] == ["chat-1", "chat-2", "chat-3"], sb
        sb_arch = get_json("/v1/sidebar?filter=sidebar&include_archived_sessions=1")
        assert [r["id"] for r in sb_arch["recent_sessions"]] == ["chat-1", "chat-2", "chat-3", "arch-web"], sb_arch
        get_json("/v1/sidebar?categories=bogus", expected=400)

        # /v1/sessions/status categories & explicit ids.
        st_ask = get_json("/v1/sessions/status?categories=ask")
        assert [r["id"] for r in st_ask["sessions"]] == ["ask-1", "ask-2"], st_ask
        st_ids = get_json("/v1/sessions/status?ids=arch-web,exec-1")
        assert {r["id"] for r in st_ids["sessions"]} == {"arch-web", "exec-1"}, st_ids
        get_json("/v1/sessions/status?ids=,,,", expected=400)
        get_json("/v1/sessions/status?categories=nope", expected=400)

    # 4. Auth enforcement on filtered listing.
    with Web(binary, "--token", "f1lt3r", "--sidebar-sessions", "web", auth=True) as w:
        assert w.get("/ui/v1/sessions?filter=sidebar")[0] == 401
        st, _, body = w.get("/ui/v1/sessions?filter=sidebar", headers={"Authorization": "Bearer f1lt3r"})
        assert st == 200 and json.loads(body)["sessions"] == [], (st, body)

    print("OK: --sidebar-sessions and sidebar/category filters match Go")


if __name__ == "__main__":
    main()

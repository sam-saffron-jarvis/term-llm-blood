#!/usr/bin/env python3
"""Sidebar session mutations: PATCH /v1/sessions/{id}, PATCH /v1/sessions/pinned-order, and DELETE 405."""

from contextlib import closing
import json
import sqlite3
import sys

from web_chat_fixture import Chat
from web_fixture import Web


def main():
    with Chat(sys.argv[1]) as c:
        s1_st, s1_h, _ = c.send("first session prompt")
        assert s1_st == 200
        s1 = s1_h["x-session-id"]
        s2_st, s2_h, _ = c.send("second session prompt")
        assert s2_st == 200
        s2 = s2_h["x-session-id"]
        s3_st, s3_h, _ = c.send("third session prompt")
        assert s3_st == 200
        s3 = s3_h["x-session-id"]

        def req(method, path, payload=None, ct="application/json"):
            headers = {"Content-Type": ct} if ct is not None else {}
            body = json.dumps(payload).encode() if payload is not None else b""
            st, hdrs, raw = c.w.request(method, "/ui" + path, body, headers)
            return st, hdrs, json.loads(raw) if raw else None

        # 1. Rename via PATCH /v1/sessions/{id} (trims whitespace) + generated titles.
        st, _, data = req("PATCH", f"/v1/sessions/{s1}", {"name": "  Renamed Alpha  "})
        assert st == 200 and data["id"] == s1 and data["name"] == "Renamed Alpha", (st, data)
        assert data["short_title"] == "Renamed Alpha" and data["long_title"] == "Renamed Alpha", data

        st, _, data = req("PATCH", f"/v1/sessions/{s2}", {
            "name": "",
            "generated_short_title": "Short Beta",
            "generated_long_title": "Long Beta Title",
        })
        assert st == 200 and data["short_title"] == "Short Beta" and data["long_title"] == "Long Beta Title", (st, data)

        listed = c.get("/v1/sessions")["sessions"]
        by_id = {row["id"]: row for row in listed}
        assert by_id[s1]["short_title"] == "Renamed Alpha", by_id[s1]
        assert by_id[s2]["short_title"] == "Short Beta" and by_id[s2]["long_title"] == "Long Beta Title", by_id[s2]

        # 2. Archive and restore (including addressing by numeric session number).
        num1 = by_id[s1]["number"]
        st, _, data = req("PATCH", f"/v1/sessions/{num1}", {"archived": True})
        assert st == 200 and data["id"] == s1 and data["archived"] is True, (st, data)
        ids_after_archive = [row["id"] for row in c.get("/v1/sessions")["sessions"]]
        assert s1 not in ids_after_archive, ids_after_archive

        st, _, data = req("PATCH", f"/v1/sessions/{s1}", {"archived": False})
        assert st == 200 and data["archived"] is False, (st, data)
        assert s1 in [row["id"] for row in c.get("/v1/sessions")["sessions"]]

        # 3. Pinning appends ranks, re-pin keeps rank, unpin clears rank.
        st, _, d1 = req("PATCH", f"/v1/sessions/{s1}", {"pinned": True})
        assert st == 200 and d1["pinned"] is True and d1["pin_order"] == 1, (st, d1)
        st, _, d2 = req("PATCH", f"/v1/sessions/{s2}", {"pinned": True})
        assert st == 200 and d2["pinned"] is True and d2["pin_order"] == 2, (st, d2)
        st, _, d1_again = req("PATCH", f"/v1/sessions/{s1}", {"pinned": True})
        assert st == 200 and d1_again["pin_order"] == 1, (st, d1_again)
        st, _, d3 = req("PATCH", f"/v1/sessions/{s3}", {"pinned": True})
        assert st == 200 and d3["pin_order"] == 3, (st, d3)

        # Archive s2 while keeping it pinned: unlisted pinned sessions must hold their slot.
        assert req("PATCH", f"/v1/sessions/{s2}", {"archived": True})[0] == 200

        # 4. PATCH /v1/sessions/pinned-order permutes only listed pins; archived pin stays rank 2.
        st, _, order = req("PATCH", "/v1/sessions/pinned-order", {"session_ids": [s3, s1]})
        assert st == 200, (st, order)
        assert order["pinned"] == [
            {"id": s3, "pin_order": 1},
            {"id": s2, "pin_order": 2},
            {"id": s1, "pin_order": 3},
        ], order

        visible = c.get("/v1/sessions")["sessions"]
        assert [row["id"] for row in visible] == [s3, s1], visible
        assert visible[0]["pinned"] is True and visible[0]["pin_order"] == 1, visible[0]
        assert visible[1]["pinned"] is True and visible[1]["pin_order"] == 3, visible[1]

        # Restore s2 and unpin s3, then check pinned-order error codes leave order intact.
        assert req("PATCH", f"/v1/sessions/{s2}", {"archived": False})[0] == 200
        st, _, unpinned = req("PATCH", f"/v1/sessions/{s3}", {"pinned": False})
        assert st == 200 and unpinned["pinned"] is False and unpinned["pin_order"] == 0, (st, unpinned)

        assert req("PATCH", "/v1/sessions/pinned-order", {"session_ids": [s1, "missing"]})[0] == 404
        assert req("PATCH", "/v1/sessions/pinned-order", {"session_ids": [s1, s3]})[0] == 409
        assert req("PATCH", "/v1/sessions/pinned-order", {"session_ids": [s1, s1]})[0] == 400
        assert req("PATCH", "/v1/sessions/pinned-order", {"session_ids": []})[0] == 400
        assert req("PATCH", "/v1/sessions/pinned-order", {"ids": [s1]})[0] == 400
        assert req("PATCH", "/v1/sessions/pinned-order", {"session_ids": [s1]}, ct=None)[0] == 415

        st, hdrs, _ = req("POST", "/v1/sessions/pinned-order", {"session_ids": [s1]})
        assert st == 405 and hdrs.get("allow") == "PATCH", (st, hdrs)
        st, hdrs, _ = req("GET", "/v1/sessions/pinned-order", None, ct=None)
        assert st == 405 and hdrs.get("allow") == "PATCH", (st, hdrs)

        # 5. Session PATCH error cases & DELETE /v1/sessions/{id} returns Go's 405 without deleting.
        assert req("PATCH", f"/v1/sessions/{s1}", {"unknown": 1})[0] == 400
        assert req("PATCH", f"/v1/sessions/{s1}", {"name": "x"}, ct=None)[0] == 415
        assert req("PATCH", "/v1/sessions/missing", {"name": "x"})[0] == 404
        assert req("PATCH", "/v1/sessions/99999", {"name": "x"})[0] == 404

        st, hdrs, _ = req("DELETE", f"/v1/sessions/{s1}", None, ct=None)
        assert st == 405 and hdrs.get("allow") == "GET, POST", (st, hdrs)
        st, hdrs, _ = req("POST", f"/v1/sessions/{s1}", {})
        assert st == 405 and hdrs.get("allow") == "GET, POST", (st, hdrs)
        # Confirm s1 was not deleted.
        assert s1 in [row["id"] for row in c.get("/v1/sessions")["sessions"]]

    # 6. Auth enforcement: unauthorized mutations return 401 and do not modify DB.
    with Web(sys.argv[1], "--token", "muttok", auth=True) as w:
        database = next(w.home.rglob("sessions.db"))
        with closing(sqlite3.connect(database)) as db, db:
            db.execute(
                "INSERT INTO sessions(id,number,name,summary,provider,provider_key,model,mode,origin,archived,pinned,pin_order,created_at,updated_at,status) "
                "VALUES('auth-s1',1,'Original','','mock','mock','tiny','chat','web',0,1,1,'2026-01-01T00:00:00Z','2026-01-01T00:00:00Z','active')"
            )
        st, _, _ = w.request("PATCH", "/ui/v1/sessions/auth-s1", b'{"name":"Hacked"}', {"Content-Type": "application/json"})
        assert st == 401, st
        st, _, _ = w.request("PATCH", "/ui/v1/sessions/pinned-order", b'{"session_ids":["auth-s1"]}', {"Content-Type": "application/json"})
        assert st == 401, st
        with closing(sqlite3.connect(database)) as db:
            name = db.execute("SELECT name FROM sessions WHERE id='auth-s1'").fetchone()[0]
            assert name == "Original", name

    print("OK: sidebar session mutations and pinned-order match Go")


if __name__ == "__main__":
    main()

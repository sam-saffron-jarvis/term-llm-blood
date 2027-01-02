#!/usr/bin/env python3
"""GET /v1/sessions/search: FTS, title ranking, filters, snippets, and validation."""

from contextlib import closing
import json
import sqlite3
import sys

from web_chat_fixture import Chat
from web_fixture import Web


def insert_session(db, sid, number, *, name="", summary="", short="", long_title="", title_source="",
                   provider="mock", provider_key="mock", model="tiny", mode="chat", origin="web",
                   archived=0, pinned=0, pin_order=None, project_id="", parent_id=None,
                   created_at="2026-01-01T00:00:00.000Z", updated_at="2026-01-01T00:00:00.000Z",
                   last_message_at=None):
    db.execute(
        "INSERT INTO sessions(id,number,name,summary,generated_short_title,generated_long_title,"
        "title_source,provider,provider_key,model,mode,origin,archived,pinned,pin_order,"
        "project_id,parent_id,created_at,updated_at,last_message_at,status) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'active')",
        (sid, number, name, summary, short, long_title, title_source, provider, provider_key,
         model, mode, origin, archived, pinned, pin_order, project_id, parent_id,
         created_at, updated_at, last_message_at),
    )


def insert_message(db, sid, role, text, seq, *, compaction_tail=0, client_id=""):
    parts = json.dumps([{"Type": "text", "Text": text}])
    cur = db.execute(
        "INSERT INTO messages(session_id,role,parts,text_content,sequence,compaction_tail,client_message_id) "
        "VALUES(?,?,?,?,?,?,?)",
        (sid, role, parts, text, seq, compaction_tail, client_id),
    )
    return cur.lastrowid


def main():
    with Chat(sys.argv[1]) as c:
        status, headers, body = c.send("seed conversation")
        assert status == 200, (status, body)
        seed_id = headers["x-session-id"]
        database = next(c.w.home.rglob("sessions.db"))

        with closing(sqlite3.connect(database)) as db, db:
            db.execute(
                "INSERT INTO projects(id,name,canonical_dir,created_at,updated_at,last_used_at) "
                "VALUES('proj-1','Infra','/tmp/infra','2026-01-01T00:00:00Z','2026-01-01T00:00:00Z','2026-01-01T00:00:00Z')"
            )
            db.execute("INSERT OR REPLACE INTO metadata(key,value) VALUES('store_instance_id','store_test_1')")

            insert_session(
                db, "s-mount", 10,
                short="Linux Mount Configuration", long_title="Linux Mount Configuration Details",
                title_source="generated", mode="chat", origin="web", pinned=1, pin_order=2,
                project_id="proj-1",
                created_at="2026-01-02T00:00:00.000Z", updated_at="2026-01-02T00:00:00.000Z",
                last_message_at="2026-01-02T00:05:00.000Z",
            )
            mount_mid = insert_message(db, "s-mount", "user", "How do I configure linux mount entries in fstab with UUIDs?", 0)
            db.execute(
                "INSERT INTO session_attention(session_id,latest_attention_seq,response_id,run_epoch,"
                "outcome,started_rev,final_rev,terminal_at,seen_through_seq,seen_rev,seen_source,updated_at) "
                "VALUES('s-mount',5,'resp_mount',1,'completed',0,2,1767312300000,3,1,'web',1767312300000)"
            )

            insert_session(
                db, "s-branch", 11, name="Branch child", mode="chat", origin="web",
                created_at="2026-01-03T00:00:00.000Z", updated_at="2026-01-03T00:00:00.000Z",
                last_message_at="2026-01-03T00:00:00.000Z",
            )
            insert_message(db, "s-branch", "assistant", "branchneedle reply text", 0)
            db.execute(
                "INSERT INTO session_branches(child_session_id,parent_session_id,fork_after_sequence,created_at) "
                "VALUES('s-branch','s-mount',0,'2026-01-03T00:00:00.000Z')"
            )

            insert_session(
                db, "s-title-only", 12, name="Design formatter", mode="chat", origin="web",
                created_at="2026-01-04T00:00:00.000Z", updated_at="2026-01-04T00:00:00.000Z",
                last_message_at="2026-01-04T00:00:00.000Z",
            )

            insert_session(
                db, "s-old", 13, name="Old sort", mode="chat", origin="tui",
                created_at="2026-01-01T01:00:00.000Z", updated_at="2026-01-01T01:00:00.000Z",
                last_message_at="2026-01-01T01:00:00.000Z",
            )
            insert_message(db, "s-old", "user", "sortneedle alpha", 0)

            insert_session(
                db, "s-new", 14, name="New sort", mode="ask", origin="tui",
                created_at="2026-01-05T01:00:00.000Z", updated_at="2026-01-05T01:00:00.000Z",
                last_message_at="2026-01-05T01:00:00.000Z",
            )
            insert_message(db, "s-new", "assistant", "sortneedle beta", 0)

            insert_session(
                db, "s-arch", 15, name="Archived web", mode="chat", origin="web", archived=1,
                created_at="2026-01-06T01:00:00.000Z", updated_at="2026-01-06T01:00:00.000Z",
                last_message_at="2026-01-06T01:00:00.000Z",
            )
            insert_message(db, "s-arch", "user", "sortneedle archived", 0)

            # Excluded rows: subagent, compaction summary, compaction tail.
            insert_session(db, "s-subagent", 16, name="Delegated", parent_id="s-mount")
            insert_message(db, "s-subagent", "user", "hiddenneedle delegated", 0)

            insert_session(db, "s-hidden", 17, name="Visible shell", origin="web")
            insert_message(db, "s-hidden", "user", "[Context Compaction] hiddenneedle summary", 0)
            insert_message(db, "s-hidden", "assistant", "hiddenneedle tail", 1, compaction_tail=1)

        def get_json(path, expected=200):
            st, hdrs, raw = c.w.request("GET", "/ui" + path)
            assert st == expected, (path, st, raw)
            return json.loads(raw), hdrs

        # 1. Full FTS search with attention, project, pinned, generated title, snippet, message_id.
        res, _ = get_json("/v1/sessions/search?q=linux%20mount")
        assert len(res["sessions"]) == 1, res
        hit = res["sessions"][0]
        assert hit["id"] == "s-mount", hit
        assert hit["short_title"] == "Linux Mount Configuration", hit
        assert hit["long_title"] == "Linux Mount Configuration Details", hit
        assert hit.get("title_generated") is True, hit
        assert hit["pinned"] is True and hit["pin_order"] == 2, hit
        assert hit["archived"] is False, hit
        assert hit["project_id"] == "proj-1" and hit["project_name"] == "Infra", hit
        assert hit["message_id"] == mount_mid, hit
        assert "**linux**" in hit["snippet"].lower() and "**mount**" in hit["snippet"].lower(), hit
        assert hit["attention_store_instance_id"] == "store_test_1", hit
        assert hit["attention_seq"] == 5 and hit["attention_unseen"] is True, hit
        assert hit["attention_response_id"] == "resp_mount" and hit["seen_rev"] == 1, hit

        # 2. Branch parent projection and query= alias.
        res, _ = get_json("/v1/sessions/search?query=branchneedle")
        assert len(res["sessions"]) == 1, res
        assert res["sessions"][0]["branch_parent_session_id"] == "s-mount", res
        assert res["sessions"][0]["branch_parent_number"] == 10, res

        # 3. Snippet opt-out vs default/invalid.
        res_omit, _ = get_json("/v1/sessions/search?q=linux%20mount&include_snippet=0")
        assert "snippet" not in res_omit["sessions"][0], res_omit
        assert res_omit["sessions"][0]["message_id"] == mount_mid, res_omit
        res_keep, _ = get_json("/v1/sessions/search?q=linux%20mount&include_snippet=invalid")
        assert res_keep["sessions"][0].get("snippet"), res_keep

        # 4. Prefix opt-in and trailing whitespace suppression on title-only match.
        assert get_json("/v1/sessions/search?q=design+form")[0]["sessions"] == []
        assert get_json("/v1/sessions/search?q=design+form&prefix=0")[0]["sessions"] == []
        assert get_json("/v1/sessions/search?q=design+form+&prefix=1")[0]["sessions"] == []
        pref = get_json("/v1/sessions/search?q=design+form&prefix=1")[0]["sessions"]
        assert len(pref) == 1 and pref[0]["id"] == "s-title-only", pref
        assert pref[0]["snippet"] == "Design formatter" and "message_id" not in pref[0], pref

        # 5. Sorting (newest / oldest) + archived filter + limit.
        newest = [r["id"] for r in get_json("/v1/sessions/search?q=sortneedle&sort=newest")[0]["sessions"]]
        assert newest == ["s-new", "s-old"], newest
        oldest = [r["id"] for r in get_json("/v1/sessions/search?q=sortneedle&sort=oldest&limit=1")[0]["sessions"]]
        assert oldest == ["s-old"], oldest
        with_arch = [r["id"] for r in get_json("/v1/sessions/search?q=sortneedle&sort=newest&include_archived=1")[0]["sessions"]]
        assert with_arch == ["s-arch", "s-new", "s-old"], with_arch
        with_arch_true = [r["id"] for r in get_json("/v1/sessions/search?q=sortneedle&sort=newest&include_archived=true")[0]["sessions"]]
        assert with_arch_true == ["s-arch", "s-new", "s-old"], with_arch_true

        # 6. Category & project_id filters.
        assert [r["id"] for r in get_json("/v1/sessions/search?q=sortneedle&categories=chat")[0]["sessions"]] == ["s-old"]
        assert [r["id"] for r in get_json("/v1/sessions/search?q=sortneedle&categories=ask")[0]["sessions"]] == ["s-new"]
        assert [r["id"] for r in get_json("/v1/sessions/search?q=sortneedle&categories=web")[0]["sessions"]] == []
        assert [r["id"] for r in get_json("/v1/sessions/search?q=sortneedle&categories=web&include_archived=1")[0]["sessions"]] == ["s-arch"]
        assert [r["id"] for r in get_json("/v1/sessions/search?q=linux%20mount&project_id=proj-1")[0]["sessions"]] == ["s-mount"]
        assert get_json("/v1/sessions/search?q=linux%20mount&project_id=other")[0]["sessions"] == []

        # 7. Subagents, compaction summaries, compaction tails excluded; blank/punctuation empty.
        assert get_json("/v1/sessions/search?q=hiddenneedle")[0]["sessions"] == []
        assert get_json("/v1/sessions/search?q=")[0]["sessions"] == []
        assert get_json("/v1/sessions/search?q=!!!")[0]["sessions"] == []

        # 8. Validation errors and method restriction.
        err, _ = get_json("/v1/sessions/search?q=sortneedle&sort=invalid", expected=400)
        assert err["error"]["type"] == "invalid_request_error", err
        err, _ = get_json("/v1/sessions/search?q=sortneedle&categories=bogus", expected=400)
        assert "invalid --sidebar-sessions value" in err["error"]["message"], err
        err, _ = get_json("/v1/sessions/search?q=sortneedle&created_by=me", expected=400)
        assert err["error"]["type"] == "invalid_request_error", err

        st, _, _ = c.w.request("POST", "/ui/v1/sessions/search?q=sortneedle", b"{}", {"Content-Type": "application/json"})
        assert st == 405, st

    # 9. Auth enforcement on /v1/sessions/search.
    with Web(sys.argv[1], "--token", "searchtok", auth=True) as w:
        assert w.get("/ui/v1/sessions/search?q=test")[0] == 401
        assert w.get("/ui/v1/sessions/search?q=test", headers={"Authorization": "Bearer wrong"})[0] == 401
        st, _, body = w.get("/ui/v1/sessions/search?q=test", headers={"Authorization": "Bearer searchtok"})
        assert st == 200 and json.loads(body) == {"sessions": []}, (st, body)

    print("OK: /v1/sessions/search matches Go behavior")


if __name__ == "__main__":
    main()

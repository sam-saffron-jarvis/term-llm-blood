#!/usr/bin/env python3
"""GET /v1/attention, POST /v1/sessions/{id}/attention/{seen,unseen}, and sidebar/status attention state."""

import json
from pathlib import Path
import sqlite3
import sys
import time

from web_fixture import Web


def seed_db(db_path: Path) -> str:
    now_ms = int(time.time() * 1000)
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute("SELECT value FROM metadata WHERE key='store_instance_id'").fetchone()
        if row and row[0]:
            store_id = row[0]
        else:
            store_id = "store_att_test_1"
            conn.execute(
                "INSERT INTO metadata(key, value) VALUES('store_instance_id', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (store_id,),
            )
        for sid, num, title, ts in (
            ("s-unseen-1", 10, "First Done", "2026-01-02T00:01:00.000Z"),
            ("s-unseen-2", 11, "Second Done", "2026-01-02T00:02:00.000Z"),
            ("s-running", 12, "Live Run", "2026-01-02T00:03:00.000Z"),
            ("s-input", 13, "Needs Approval", "2026-01-02T00:04:00.000Z"),
        ):
            conn.execute(
                "INSERT INTO sessions(id, number, provider, provider_key, model, name, summary, "
                "generated_short_title, generated_long_title, title_source, mode, origin, project_id, status, "
                "created_at, updated_at, last_message_at, transcript_rev) "
                "VALUES(?, ?, 'ollama', '', 'tiny', ?, '', ?, '', '', 'chat', 'web', '', 'active', ?, ?, ?, 4)",
                (sid, num, title, title, ts, ts, ts),
            )
        # Historical + latest lifecycle rows for s-unseen-2 so unseen rolls back to previous marker (seq=12).
        conn.execute(
            "INSERT INTO serve_response_lifecycle(response_id, session_id, run_epoch, state, owner_instance_id, "
            "fencing_token, lease_expires_at, started_rev, final_rev, durable_output_count, attention_seq, "
            "started_at, ended_at, updated_at) "
            "VALUES('resp_u2_old', 's-unseen-2', 1, 'completed', 'owner-1', 1, ?, 0, 2, 1, 12, ?, ?, ?)",
            (now_ms - 50_000, now_ms - 60_000, now_ms - 55_000, now_ms - 55_000),
        )
        conn.execute(
            "INSERT INTO serve_response_lifecycle(response_id, session_id, run_epoch, state, owner_instance_id, "
            "fencing_token, lease_expires_at, started_rev, final_rev, durable_output_count, attention_seq, "
            "started_at, ended_at, updated_at) "
            "VALUES('resp_u2_new', 's-unseen-2', 2, 'completed', 'owner-1', 2, ?, 2, 4, 1, 25, ?, ?, ?)",
            (now_ms - 10_000, now_ms - 20_000, now_ms - 15_000, now_ms - 15_000),
        )
        conn.execute(
            "INSERT INTO session_attention(session_id, latest_attention_seq, response_id, run_epoch, outcome, "
            "started_rev, final_rev, terminal_at, seen_through_seq, seen_rev, seen_source, updated_at) "
            "VALUES('s-unseen-1', 10, 'resp_u1', 1, 'completed', 0, 2, ?, 0, 0, '', ?)",
            (now_ms - 40_000, now_ms - 40_000),
        )
        conn.execute(
            "INSERT INTO session_attention(session_id, latest_attention_seq, response_id, run_epoch, outcome, "
            "started_rev, final_rev, terminal_at, seen_through_seq, seen_rev, seen_source, updated_at) "
            "VALUES('s-unseen-2', 25, 'resp_u2_new', 2, 'completed', 2, 4, ?, 12, 1, 'web', ?)",
            (now_ms - 15_000, now_ms - 15_000),
        )
        # Active running lifecycle rows: s-running (plain running) and s-input (running + interaction required).
        conn.execute(
            "INSERT INTO serve_response_lifecycle(response_id, session_id, run_epoch, state, owner_instance_id, "
            "fencing_token, lease_expires_at, started_rev, final_rev, durable_output_count, attention_seq, "
            "started_at, updated_at) "
            "VALUES('resp_run', 's-running', 1, 'running', 'other-owner', 3, ?, 2, 2, 0, 0, ?, ?)",
            (now_ms + 300_000, now_ms - 5_000, now_ms - 5_000),
        )
        conn.execute(
            "INSERT INTO serve_response_lifecycle(response_id, session_id, run_epoch, state, owner_instance_id, "
            "fencing_token, lease_expires_at, started_rev, final_rev, durable_output_count, attention_seq, "
            "interaction_required_count, interaction_required_kinds, interaction_required_since, interaction_state_rev, "
            "started_at, updated_at) "
            "VALUES('resp_input', 's-input', 1, 'running', 'other-owner', 4, ?, 2, 2, 0, 0, "
            "2, '[\"approval\",\"ask_user\"]', ?, 7, ?, ?)",
            (now_ms + 300_000, now_ms - 2_000, now_ms - 3_000, now_ms - 2_000),
        )
        conn.commit()
        return store_id
    finally:
        conn.close()


def main():
    binary = sys.argv[1]
    token = "attention-secret"
    auth = {"Authorization": f"Bearer {token}"}
    jauth = {**auth, "Content-Type": "application/json"}

    w = Web(binary, "--token", token, auth=True)
    w.env["XDG_DATA_HOME"] = str(w.home / ".local" / "share")
    with w:
        assert w.get("/ui/v1/sessions", headers=auth)[0] == 200
        db_path = Path(w.env["XDG_DATA_HOME"]) / "term-llm" / "sessions.db"
        assert db_path.exists(), db_path
        sid = seed_db(db_path)

        # 1. Auth checks (denied actions mutate nothing).
        assert w.get("/ui/v1/attention?kind=unseen")[0] == 401
        st, _, _ = w.request(
            "POST",
            "/ui/v1/sessions/s-unseen-2/attention/seen",
            json.dumps({"store_instance_id": sid, "through_seq": 25}).encode(),
            {"Content-Type": "application/json"},
        )
        assert st == 401, st

        # 2. Method & query validation.
        st, hdrs, _ = w.request("POST", "/ui/v1/attention?kind=unseen", b"{}", jauth)
        assert st == 405 and hdrs.get("allow") == "GET", (st, hdrs)
        assert w.get("/ui/v1/attention", headers=auth)[0] == 400
        assert w.get("/ui/v1/attention?kind=bogus", headers=auth)[0] == 400
        assert w.get("/ui/v1/attention?kind=unseen&limit=0", headers=auth)[0] == 400
        assert w.get("/ui/v1/attention?kind=unseen&limit=501", headers=auth)[0] == 400
        assert w.get("/ui/v1/attention?kind=unseen&snapshot_version=0", headers=auth)[0] == 400
        assert w.get("/ui/v1/attention?kind=unseen&cursor=!!!", headers=auth)[0] == 409

        # 3. GET /v1/attention?kind=unseen with pagination + ETag / 304.
        st, hdrs, body = w.get("/ui/v1/attention?kind=unseen&limit=1", headers=auth)
        assert st == 200, (st, body)
        etag = hdrs.get("etag", "")
        assert etag and hdrs.get("cache-control") == "private, no-cache", hdrs
        page1 = json.loads(body)
        assert page1["protocol_version"] == 1, page1
        assert page1["store_instance_id"] == sid, page1
        assert page1["has_more"] is True and page1.get("next_cursor"), page1
        assert len(page1["items"]) == 1 and page1["items"][0]["session_id"] == "s-unseen-2", page1
        assert page1["items"][0]["attention_seq"] == 25 and page1["items"][0]["seen_through_seq"] == 12, page1

        # Conditional revalidation returns 304 Not Modified.
        st304, _, body304 = w.get("/ui/v1/attention?kind=unseen&limit=1", headers={**auth, "If-None-Match": etag})
        assert st304 == 304 and body304 == b"", (st304, body304)

        # Page 2 using next_cursor + matching snapshot_version.
        snap = page1["snapshot_version"]
        cur = page1["next_cursor"]
        st, _, body = w.get(f"/ui/v1/attention?kind=unseen&limit=1&cursor={cur}&snapshot_version={snap}", headers=auth)
        assert st == 200, (st, body)
        page2 = json.loads(body)
        assert page2["has_more"] is False and len(page2["items"]) == 1, page2
        assert page2["items"][0]["session_id"] == "s-unseen-1" and page2["items"][0]["attention_seq"] == 10, page2

        # Mismatched snapshot_version returns 409.
        st, _, _ = w.get(f"/ui/v1/attention?kind=unseen&limit=1&snapshot_version={snap + 999}", headers=auth)
        assert st == 409, st

        # 4. GET /v1/attention?kind=running and kind=input_required.
        st, _, body = w.get("/ui/v1/attention?kind=running", headers=auth)
        assert st == 200, (st, body)
        running = json.loads(body)
        assert running["protocol_version"] == 1, running
        assert [it["session_id"] for it in running["items"]] == ["s-running", "s-input"], running

        st, _, body = w.get("/ui/v1/attention?kind=input_required", headers=auth)
        assert st == 200, (st, body)
        inp = json.loads(body)
        assert inp["protocol_version"] == 2 and len(inp["items"]) == 1, inp
        item = inp["items"][0]
        assert item["session_id"] == "s-input" and item["interaction_required"] is True, item
        assert item["pending_interaction_count"] == 2 and item["interaction_state_rev"] == 7, item
        assert item["pending_interaction_kinds"] == ["approval", "ask_user"], item

        # 5. Sidebar, /v1/sessions, and /v1/sessions/status reflect authoritative attention + active_run.
        st, _, body = w.get("/ui/v1/sessions", headers=auth)
        assert st == 200
        by_id = {s["id"]: s for s in json.loads(body)["sessions"]}
        u2 = by_id["s-unseen-2"]
        assert u2["attention_store_instance_id"] == sid, u2
        assert u2["attention_seq"] == 25 and u2["seen_through_seq"] == 12 and u2["seen_rev"] == 1, u2
        assert u2["attention_unseen"] is True and u2["attention_outcome"] == "completed", u2

        st, _, body = w.get("/ui/v1/sessions/status", headers=auth)
        assert st == 200
        st_by_id = {s["id"]: s for s in json.loads(body)["sessions"]}
        assert st_by_id["s-running"].get("active_run") is True, st_by_id["s-running"]
        assert not st_by_id["s-unseen-2"].get("active_run", False) and st_by_id["s-unseen-2"]["attention_unseen"] is True

        # 6. POST /v1/sessions/{id}/attention/seen validation + conflict + success + idempotency.
        st, hdrs, _ = w.get("/ui/v1/sessions/s-unseen-2/attention/seen", headers=auth)
        assert st == 405 and hdrs.get("allow") == "POST", (st, hdrs)
        st, _, _ = w.request("POST", "/ui/v1/sessions/s-unseen-2/attention/seen", b"{}", {**auth, "Content-Type": "text/plain"})
        assert st == 415, st
        st, _, _ = w.request(
            "POST", "/ui/v1/sessions/s-unseen-2/attention/seen",
            json.dumps({"store_instance_id": sid, "through_seq": 25, "extra": 1}).encode(), jauth,
        )
        assert st == 400, st
        # Wrong store_instance_id -> 409; over-latest seq -> 409; missing session -> 404.
        st, _, _ = w.request(
            "POST", "/ui/v1/sessions/s-unseen-2/attention/seen",
            json.dumps({"store_instance_id": "store_wrong", "through_seq": 25}).encode(), jauth,
        )
        assert st == 409, st
        st, _, _ = w.request(
            "POST", "/ui/v1/sessions/s-unseen-2/attention/seen",
            json.dumps({"store_instance_id": sid, "through_seq": 26}).encode(), jauth,
        )
        assert st == 409, st
        st, _, _ = w.request(
            "POST", "/ui/v1/sessions/no-such-session/attention/seen",
            json.dumps({"store_instance_id": sid, "through_seq": 25}).encode(), jauth,
        )
        assert st == 404, st

        # Valid seen write with X-Term-LLM-Attention-Source: web
        st, _, body = w.request(
            "POST", "/ui/v1/sessions/s-unseen-2/attention/seen",
            json.dumps({"store_instance_id": sid, "through_seq": 25}).encode(),
            {**jauth, "X-Term-LLM-Attention-Source": "web"},
        )
        assert st == 200, (st, body)
        seen_state = json.loads(body)
        assert seen_state["attention_unseen"] is False and seen_state["seen_through_seq"] == 25, seen_state
        assert seen_state["seen_rev"] == 2 and seen_state["seen_source"] == "web" and seen_state.get("seen_at"), seen_state

        # Repeat seen is idempotent (seen_rev stays 2).
        st, _, body = w.request(
            "POST", "/ui/v1/sessions/s-unseen-2/attention/seen",
            json.dumps({"store_instance_id": sid, "through_seq": 25}).encode(), jauth,
        )
        assert st == 200 and json.loads(body)["seen_rev"] == 2, (st, body)

        # Sidebar and /v1/attention now show s-unseen-2 as seen; old ETag is invalidated (200 not 304).
        st, _, body = w.get("/ui/v1/attention?kind=unseen&limit=1", headers={**auth, "If-None-Match": etag})
        assert st == 200, st
        after_seen = json.loads(body)
        assert [it["session_id"] for it in after_seen["items"]] == ["s-unseen-1"], after_seen

        st, _, body = w.get("/ui/v1/sidebar", headers=auth)
        assert st == 200
        sb_by_id = {s["id"]: s for s in json.loads(body)["recent_sessions"]}
        assert not sb_by_id["s-unseen-2"].get("attention_unseen", False) and sb_by_id["s-unseen-2"]["seen_through_seq"] == 25

        # 7. POST /v1/sessions/{id}/attention/unseen reopens latest completion to previous marker (seq=12).
        st, _, _ = w.request(
            "POST", "/ui/v1/sessions/no-such-session/attention/unseen",
            json.dumps({"store_instance_id": sid, "through_seq": 25}).encode(), jauth,
        )
        assert st == 404, st
        st, _, _ = w.request(
            "POST", "/ui/v1/sessions/s-unseen-2/attention/unseen",
            json.dumps({"store_instance_id": sid, "through_seq": 12}).encode(), jauth,
        )
        assert st == 409, st

        st, _, body = w.request(
            "POST", "/ui/v1/sessions/s-unseen-2/attention/unseen",
            json.dumps({"store_instance_id": sid, "through_seq": 25}).encode(), jauth,
        )
        assert st == 200, (st, body)
        unseen_state = json.loads(body)
        assert unseen_state["attention_unseen"] is True and unseen_state["seen_through_seq"] == 12, unseen_state
        assert unseen_state["seen_rev"] == 3 and unseen_state["seen_source"] == "manual", unseen_state
        assert not unseen_state.get("seen_at") or unseen_state["seen_at"] == "0001-01-01T00:00:00Z", unseen_state

        # Re-calling unseen on an already-unseen marker returns 409.
        st, _, _ = w.request(
            "POST", "/ui/v1/sessions/s-unseen-2/attention/unseen",
            json.dumps({"store_instance_id": sid, "through_seq": 25}).encode(), jauth,
        )
        assert st == 409, st

        # s-unseen-2 reappears in /v1/attention?kind=unseen and /v1/sidebar!
        st, _, body = w.get("/ui/v1/attention?kind=unseen", headers=auth)
        assert st == 200 and [it["session_id"] for it in json.loads(body)["items"]] == ["s-unseen-2", "s-unseen-1"]
        st, _, body = w.get("/ui/v1/sidebar", headers=auth)
        assert st == 200
        sb_by_id = {s["id"]: s for s in json.loads(body)["recent_sessions"]}
        assert sb_by_id["s-unseen-2"]["attention_unseen"] is True and sb_by_id["s-unseen-2"]["seen_source"] == "manual"


if __name__ == "__main__":
    main()

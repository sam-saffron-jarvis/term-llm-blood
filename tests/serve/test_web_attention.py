#!/usr/bin/env python3
"""GET /v1/attention, POST /v1/sessions/{id}/attention/{seen,unseen}, and sidebar/status attention state."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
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

    # 8. Real turn lifecycle end-to-end + expired lease recovery across restart:
    #    running during slow stream -> unseen on completion -> disappears when marked seen ->
    #    stays seen across server restart (and crashed expired running row recovers to orphaned unseen) ->
    #    second turn on same session goes running -> unseen.
    turn_started = threading.Event()
    turn_release = threading.Event()
    llm_calls = [0]

    class FakeLLMHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            llm_calls[0] += 1
            n = int(self.headers.get("Content-Length") or 0)
            if n:
                self.rfile.read(n)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            first = json.dumps({
                "id": "chatcmpl-1",
                "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": {"role": "assistant", "content": "Hello "}, "finish_reason": None}],
            })
            self.wfile.write(f"data: {first}\n\n".encode())
            self.wfile.flush()
            turn_started.set()
            turn_release.wait(timeout=10)
            second = json.dumps({
                "id": "chatcmpl-1",
                "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": {"content": "world!"}, "finish_reason": "stop"}],
            })
            self.wfile.write(f"data: {second}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

    llm_srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeLLMHandler)
    llm_port = llm_srv.server_address[1]
    llm_thread = threading.Thread(target=llm_srv.serve_forever, daemon=True)
    llm_thread.start()

    try:
        with tempfile.TemporaryDirectory() as shared_xdg:
            w2 = Web(binary, "--token", token, "--no-projects", auth=True, base_url=f"http://127.0.0.1:{llm_port}/v1")
            w2.env["XDG_DATA_HOME"] = shared_xdg

            def run_streaming_turn(web_inst, prompt, session_id="", client_id=""):
                result = {}

                def worker():
                    conn = http.client.HTTPConnection("127.0.0.1", web_inst.port, timeout=15)
                    try:
                        hdrs = {**jauth, "Accept": "text/event-stream"}
                        if session_id:
                            hdrs["X-Term-LLM-Session-ID"] = session_id
                        payload = {"input": prompt, "stream": True}
                        if client_id:
                            payload["client_message_id"] = client_id
                        conn.request("POST", "/ui/v1/responses", json.dumps(payload).encode(), hdrs)
                        resp = conn.getresponse()
                        result["status"] = resp.status
                        result["sid"] = resp.getheader("X-Session-ID") or resp.getheader("X-Term-LLM-Session-ID") or session_id
                        result["body"] = resp.read()
                    finally:
                        conn.close()

                t = threading.Thread(target=worker)
                t.start()
                return t, result

            with w2:
                turn_started.clear()
                turn_release.clear()
                t1, res1 = run_streaming_turn(w2, "First real prompt", client_id="c-real-1")
                assert turn_started.wait(timeout=10), "turn 1 did not reach fake LLM"

                # Poll /v1/attention?kind=running while turn 1 is actively streaming.
                seen_running = []
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    st, _, body = w2.get("/ui/v1/attention?kind=running", headers=auth)
                    if st == 200:
                        seen_running = json.loads(body)["items"]
                        if seen_running:
                            break
                    time.sleep(0.05)
                assert len(seen_running) == 1 and seen_running[0]["lifecycle_state"] == "running", seen_running
                real_sid = seen_running[0]["session_id"]

                # Let turn 1 complete.
                turn_release.set()
                t1.join(timeout=10)
                assert not t1.is_alive() and res1.get("status") == 200, res1

                # Turn 1 must leave kind=running and appear in kind=unseen.
                st, _, body = w2.get("/ui/v1/attention?kind=running", headers=auth)
                assert st == 200 and json.loads(body)["items"] == [], body
                st, _, body = w2.get("/ui/v1/attention?kind=unseen", headers=auth)
                assert st == 200
                unseen1 = json.loads(body)
                assert len(unseen1["items"]) == 1, unseen1
                it1 = unseen1["items"][0]
                assert it1["session_id"] == real_sid and it1["outcome"] == "completed" and it1["attention_seq"] > 0, it1
                store_id2 = unseen1["store_instance_id"]
                seq1 = it1["attention_seq"]

                # Mark turn 1 seen -> disappears from kind=unseen.
                st, _, body = w2.request(
                    "POST", f"/ui/v1/sessions/{real_sid}/attention/seen",
                    json.dumps({"store_instance_id": store_id2, "through_seq": seq1}).encode(), jauth,
                )
                assert st == 200 and json.loads(body)["attention_unseen"] is False, (st, body)
                st, _, body = w2.get("/ui/v1/attention?kind=unseen", headers=auth)
                assert st == 200 and json.loads(body)["items"] == [], body

            # Simulate a crashed server leaving an expired state='running' row in sessions.db
            # right before restart.
            shared_db = Path(shared_xdg) / "term-llm" / "sessions.db"
            now_ms = int(time.time() * 1000)
            with sqlite3.connect(shared_db) as db:
                db.execute(
                    "INSERT INTO sessions(id,number,name,summary,provider,provider_key,model,mode,origin,status,created_at,updated_at,last_message_at,user_turns,transcript_rev) "
                    "VALUES('s-crashed',20,'Crashed Chat','Crashed Chat','ollama','ollama','tiny','chat','web','active',datetime('now'),datetime('now'),datetime('now'),1,2)"
                )
                db.execute(
                    "INSERT INTO serve_response_lifecycle(response_id,session_id,run_epoch,state,owner_instance_id,fencing_token,lease_expires_at,started_rev,final_rev,durable_output_count,attention_seq,started_at,updated_at) "
                    "VALUES('resp_crashed','s-crashed',1,'running','dead-owner',999,?,2,2,0,0,?,?)",
                    (now_ms - 60000, now_ms - 120000, now_ms - 60000),
                )
                db.commit()

            # Restart a brand-new server process pointing at the SAME shared_xdg / sessions.db.
            w3 = Web(binary, "--token", token, "--no-projects", auth=True, base_url=f"http://127.0.0.1:{llm_port}/v1")
            w3.env["XDG_DATA_HOME"] = shared_xdg
            with w3:
                # 1) real_sid stays seen after restart!
                # 2) s-crashed is recovered from expired running -> orphaned unseen (never stuck active_run)!
                deadline = time.monotonic() + 3
                running_items = None
                while time.monotonic() < deadline:
                    st, _, body = w3.get("/ui/v1/attention?kind=running", headers=auth)
                    assert st == 200, (st, body)
                    running_items = json.loads(body)["items"]
                    if running_items == []:
                        break
                    time.sleep(0.05)
                assert running_items == [], running_items

                st, _, body = w3.get("/ui/v1/attention?kind=unseen", headers=auth)
                assert st == 200
                u_after = json.loads(body)
                assert u_after["store_instance_id"] == store_id2, u_after
                u_ids = {it["session_id"]: it for it in u_after["items"]}
                assert real_sid not in u_ids, u_ids
                assert "s-crashed" in u_ids and u_ids["s-crashed"]["outcome"] == "orphaned", u_ids

                st, _, body = w3.get("/ui/v1/sessions/status", headers=auth)
                assert st == 200
                st_map = {s["id"]: s for s in json.loads(body)["sessions"]}
                assert "s-crashed" in st_map and not st_map["s-crashed"].get("active_run", False), st_map["s-crashed"]

                # Turn 2 on the existing persisted session: durable running row -> unseen on completion.
                turn_started.clear()
                turn_release.clear()
                t2, res2 = run_streaming_turn(w3, "Second real prompt", session_id=real_sid, client_id="c-real-2")
                assert turn_started.wait(timeout=10), "turn 2 did not reach fake LLM"
                running2 = []
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    st, _, body = w3.get("/ui/v1/attention?kind=running", headers=auth)
                    if st == 200:
                        running2 = json.loads(body)["items"]
                        if running2:
                            break
                    time.sleep(0.05)
                assert len(running2) == 1 and running2[0]["session_id"] == real_sid and running2[0]["lifecycle_state"] == "running", running2
                turn_release.set()
                t2.join(timeout=10)
                assert not t2.is_alive() and res2.get("status") == 200, res2

                st, _, body = w3.get("/ui/v1/attention?kind=unseen", headers=auth)
                assert st == 200
                unseen2 = {it["session_id"]: it for it in json.loads(body)["items"]}
                assert real_sid in unseen2 and unseen2[real_sid]["attention_seq"] > seq1, unseen2

                # Verify per-process owner_instance_id: must start with "owner_", differ from
                # store_instance_id, and differ between server process w2 (turn 1) and w3 (turn 2).
                with sqlite3.connect(shared_db) as db:
                    owners = [
                        row[0]
                        for row in db.execute(
                            "SELECT owner_instance_id FROM serve_response_lifecycle WHERE session_id=? ORDER BY started_at ASC",
                            (real_sid,),
                        ).fetchall()
                    ]
                assert len(owners) == 2, owners
                assert all(o.startswith("owner_") and o != store_id2 for o in owners), (owners, store_id2)
                assert owners[0] != owners[1], f"expected distinct per-process owners, got {owners}"

                # Foreign-owner admission refusal: insert a live running row owned by another
                # process, then post a turn. Must be refused (409), provider must NOT be called,
                # and the foreign lifecycle row must be completely unchanged.
                now_ms = int(time.time() * 1000)
                foreign_exp = now_ms + 60000
                with sqlite3.connect(shared_db) as db:
                    db.execute(
                        "INSERT INTO serve_response_lifecycle(response_id,session_id,run_epoch,state,owner_instance_id,fencing_token,lease_expires_at,started_rev,final_rev,durable_output_count,attention_seq,started_at,updated_at) "
                        "VALUES('resp_foreign_live',?,2,'running','owner_other_proc',7777,?,4,4,0,0,?,?)",
                        (real_sid, foreign_exp, now_ms, now_ms),
                    )
                    db.commit()

                before_calls = llm_calls[0]
                st, _, body = w3.request(
                    "POST",
                    "/ui/v1/responses",
                    json.dumps({"input": "Must be refused", "stream": True, "client_message_id": "c-foreign-refuse"}).encode(),
                    {**jauth, "X-Term-LLM-Session-ID": real_sid, "X-Term-LLM-UI-Version": "test"},
                )
                assert st == 409, (st, body)
                assert llm_calls[0] == before_calls, f"provider was called despite foreign owner ({before_calls} -> {llm_calls[0]})"

                with sqlite3.connect(shared_db) as db:
                    rows = db.execute(
                        "SELECT response_id, state, owner_instance_id, fencing_token, lease_expires_at "
                        "FROM serve_response_lifecycle WHERE session_id=? AND state='running'",
                        (real_sid,),
                    ).fetchall()
                assert rows == [("resp_foreign_live", "running", "owner_other_proc", 7777, foreign_exp)], rows
    finally:
        llm_srv.shutdown()
        llm_srv.server_close()


if __name__ == "__main__":
    main()

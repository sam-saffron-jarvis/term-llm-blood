#!/usr/bin/env python3
"""Verify timer-driven response run lease renewal during a 40s silent provider wait with no browser polling,
and verify that finalizing after losing the lease does not write a completed attention row."""

import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time

from web_fixture import Web


def main():
    binary = sys.argv[1]
    token = "lease-secret"
    auth = {"Authorization": f"Bearer {token}"}
    jauth = {**auth, "Content-Type": "application/json"}

    turn_num = [0]
    turn2_entered = threading.Event()
    turn2_release = threading.Event()
    turn3_entered = threading.Event()
    turn3_release = threading.Event()

    class SilentProviderHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n:
                self.rfile.read(n)
            turn_num[0] += 1
            cur = turn_num[0]
            if cur == 2:
                # Stay completely silent BEFORE sending headers/bytes for the full wait window.
                turn2_entered.set()
                turn2_release.wait(timeout=60)
            elif cur == 3:
                turn3_entered.set()
                turn3_release.wait(timeout=15)

            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunk = json.dumps({
                "id": f"chatcmpl-{cur}",
                "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": {"role": "assistant", "content": f"reply-{cur}"}, "finish_reason": "stop"}],
            })
            self.wfile.write(f"data: {chunk}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

    llm_srv = ThreadingHTTPServer(("127.0.0.1", 0), SilentProviderHandler)
    llm_port = llm_srv.server_address[1]
    threading.Thread(target=llm_srv.serve_forever, daemon=True).start()

    try:
        with tempfile.TemporaryDirectory() as shared_xdg:
            w = Web(binary, "--token", token, "--no-projects", auth=True, base_url=f"http://127.0.0.1:{llm_port}/v1")
            w.env["XDG_DATA_HOME"] = shared_xdg
            db_path = Path(shared_xdg) / "term-llm" / "sessions.db"

            def start_turn(prompt, sid="", cid=""):
                res = {}

                def run():
                    conn = http.client.HTTPConnection("127.0.0.1", w.port, timeout=70)
                    try:
                        hdrs = {**jauth, "Accept": "text/event-stream", "X-Term-LLM-UI-Version": "test"}
                        if sid:
                            hdrs["X-Term-LLM-Session-ID"] = sid
                        payload = {"input": prompt, "stream": True}
                        if cid:
                            payload["client_message_id"] = cid
                        conn.request("POST", "/ui/v1/responses", json.dumps(payload).encode(), hdrs)
                        resp = conn.getresponse()
                        res["status"] = resp.status
                        res["body"] = resp.read()
                    finally:
                        conn.close()

                t = threading.Thread(target=run)
                t.start()
                return t, res

            with w:
                # Turn 1: create the durable session quickly.
                t1, r1 = start_turn("Create session", cid="c-lease-1")
                t1.join(timeout=15)
                assert not t1.is_alive() and r1.get("status") == 200, r1

                st, _, body = w.get("/ui/v1/attention?kind=unseen", headers=auth)
                assert st == 200, (st, body)
                att1 = json.loads(body)
                sid = att1["items"][0]["session_id"]
                store_id = att1["store_instance_id"]

                # Turn 2: provider is completely silent for 40 seconds with NO browser requests.
                # A second SQLite connection polls lease_expires_at every second.
                t2, r2 = start_turn("Silent 40s turn", sid=sid, cid="c-lease-2")
                assert turn2_entered.wait(timeout=10), "turn 2 never reached silent provider"

                initial_exp = None
                max_exp = 0
                renewals = 0
                prev_exp = None
                start_mono = time.monotonic()
                while time.monotonic() - start_mono < 40.0:
                    now_ms = int(time.time() * 1000)
                    with sqlite3.connect(db_path, timeout=5) as db:
                        row = db.execute(
                            "SELECT state, owner_instance_id, lease_expires_at FROM serve_response_lifecycle "
                            "WHERE session_id=? AND state='running' ORDER BY started_at DESC LIMIT 1",
                            (sid,),
                        ).fetchone()
                    assert row is not None, "running lifecycle row vanished during silent 40s wait"
                    state, owner, exp = row
                    assert state == "running", row
                    assert owner.startswith("owner_") and owner != store_id, (owner, store_id)
                    # Lease must NEVER be more than the 5s orphan grace in the past.
                    assert exp >= now_ms - 5000, f"lease expired during silent wait: exp={exp} now={now_ms} diff={exp - now_ms}ms"
                    if initial_exp is None:
                        initial_exp = exp
                    if prev_exp is not None and exp > prev_exp:
                        renewals += 1
                    prev_exp = exp
                    if exp > max_exp:
                        max_exp = exp
                    time.sleep(1.0)

                assert renewals >= 2 and max_exp > initial_exp + 20000, (
                    f"expected periodic lease renewals over 40s: renewals={renewals}, initial={initial_exp}, max={max_exp}"
                )

                turn2_release.set()
                t2.join(timeout=15)
                assert not t2.is_alive() and r2.get("status") == 200, r2

                # Verify turn 2 finalized cleanly as completed and unseen.
                st, _, body = w.get("/ui/v1/attention?kind=unseen", headers=auth)
                assert st == 200, (st, body)
                u2 = json.loads(body)["items"]
                assert len(u2) == 1 and u2[0]["outcome"] == "completed", u2

                # Turn 3: simulate losing the lease (another server orphaned our row) before finish.
                # Finalization must NOT overwrite state='orphaned' or replace attention outcome with 'completed'.
                t3, r3 = start_turn("Lease lost turn", sid=sid, cid="c-lease-3")
                assert turn3_entered.wait(timeout=10), "turn 3 never reached provider"
                with sqlite3.connect(db_path, timeout=5) as db:
                    row = db.execute(
                        "SELECT response_id FROM serve_response_lifecycle WHERE session_id=? AND state='running'",
                        (sid,),
                    ).fetchone()
                    assert row is not None
                    rid3 = row[0]
                    now_ms = int(time.time() * 1000)
                    db.execute(
                        "UPDATE serve_response_lifecycle SET state='orphaned', ended_at=?, updated_at=? WHERE response_id=?",
                        (now_ms, now_ms, rid3),
                    )
                    db.execute(
                        "INSERT INTO session_change_log(kind, session_id, transcript_rev) VALUES('session.attention_changed', ?, 6)",
                        (sid,),
                    )
                    orphan_seq = db.execute("SELECT last_insert_rowid()").fetchone()[0]
                    db.execute(
                        "UPDATE session_attention SET latest_attention_seq=?, response_id=?, outcome='orphaned', terminal_at=?, updated_at=? WHERE session_id=?",
                        (orphan_seq, rid3, now_ms, now_ms, sid),
                    )
                    db.commit()

                turn3_release.set()
                t3.join(timeout=15)
                assert not t3.is_alive() and r3.get("status") == 200, r3

                with sqlite3.connect(db_path, timeout=5) as db:
                    lc_state = db.execute("SELECT state FROM serve_response_lifecycle WHERE response_id=?", (rid3,)).fetchone()[0]
                    att_row = db.execute("SELECT outcome, latest_attention_seq FROM session_attention WHERE session_id=?", (sid,)).fetchone()
                assert lc_state == "orphaned", lc_state
                assert att_row == ("orphaned", orphan_seq), att_row
    finally:
        llm_srv.shutdown()
        llm_srv.server_close()


if __name__ == "__main__":
    main()

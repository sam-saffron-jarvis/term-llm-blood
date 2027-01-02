#!/usr/bin/env python3
"""Pinned-order isolation across bound/unbound owners and metadata PATCH while running."""

from contextlib import closing
import http.client
import json
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

from web_agent_fixture import Fixture
from test_web_agent_controls import events, finish, start, text_of


def req(base_url, method, path, payload=None, *, token=""):
    u = urlsplit(base_url)
    prefix = u.path.rstrip("/")
    conn = http.client.HTTPConnection(u.hostname, u.port, timeout=6)
    try:
        headers = {"Host": f"{u.hostname}:{u.port}"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        body = b""
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode()
        conn.request(method, prefix + path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        return resp.status, json.loads(raw) if raw else None
    finally:
        conn.close()


def all_pins(database):
    with closing(sqlite3.connect(database)) as db:
        return db.execute(
            "SELECT id, pin_order FROM sessions WHERE COALESCE(pinned,0) ORDER BY pin_order ASC, id ASC"
        ).fetchall()


def start_unbound(binary, fx, token):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen(
        [binary, "serve", "web", "--port", str(port), "--base-path", "/ui", "--token", token],
        cwd=fx.home, env=fx.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    for _ in range(150):
        if proc.poll() is not None:
            raise AssertionError(proc.stdout.read()[:400])
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return proc, f"http://127.0.0.1:{port}/ui"
        except OSError:
            time.sleep(0.02)
    proc.kill()
    raise AssertionError("unbound server did not start")


def main():
    binary = sys.argv[1]
    hold_started = threading.Event()
    release_stream = threading.Event()
    hold_turn = [False]

    def peer(body, _count):
        if hold_turn[0]:
            hold_started.set()
            assert release_stream.wait(timeout=10), "stream release timed out"
            return "Finished after concurrent PATCH."
        return "Simple reply."

    with Fixture(peer) as fx:
        # 1. Create two owned sessions via the agent-bound server.
        with fx.serve(binary) as server:
            with start(server, "First owned chat", agent=fx.agent, token=fx.token) as (_, r1):
                sid_a = r1.headers["X-Session-ID"]
                assert text_of(finish(events(r1), "response.completed")) == "Simple reply."
            with start(server, "Second owned chat", agent=fx.agent, token=fx.token) as (_, r2):
                sid_b = r2.headers["X-Session-ID"]
                assert text_of(finish(events(r2), "response.completed")) == "Simple reply."

            database = next(fx.home.rglob("sessions.db"))
            # Insert foreign pinned sessions: an unbound web session (rank 1) and
            # another agent's session (rank 3), interleaved around owned ranks 2 and 4.
            with closing(sqlite3.connect(database)) as db, db:
                db.execute(
                    "INSERT INTO sessions(id,number,name,summary,provider,provider_key,model,mode,origin,"
                    "archived,pinned,pin_order,created_at,updated_at,last_message_at,status) "
                    "VALUES('other-unbound',100,'Other Unbound','','ollama','ollama','tiny','chat','web',"
                    "0,1,1,'2026-01-01T00:00:00.000Z','2026-01-01T00:00:00.000Z','2026-01-01T00:00:00.000Z','active')"
                )
                db.execute(
                    "INSERT INTO sessions(id,number,name,summary,provider,provider_key,model,mode,origin,agent,cwd,"
                    "archived,pinned,pin_order,created_at,updated_at,last_message_at,status) "
                    "VALUES('other-agent',101,'Other Agent','','ollama','ollama','tiny','chat','web','someone-else','/elsewhere',"
                    "0,1,3,'2026-01-02T00:00:00.000Z','2026-01-02T00:00:00.000Z','2026-01-02T00:00:00.000Z','active')"
                )
                db.execute("INSERT INTO metadata(key,value) VALUES('blood.web.root.other-agent','/other-agents')")
                db.execute("UPDATE sessions SET pinned=1, pin_order=2 WHERE id=?", (sid_a,))
                db.execute("UPDATE sessions SET pinned=1, pin_order=4 WHERE id=?", (sid_b,))

            # Reorder the agent's own pinned sessions [sid_b, sid_a].
            st, res = req(server.url, "PATCH", "/v1/sessions/pinned-order",
                          {"session_ids": [sid_b, sid_a]}, token=fx.token)
            assert st == 200, (st, res)
            # Other owners' IDs MUST NOT appear in the response.
            assert res["pinned"] == [
                {"id": sid_b, "pin_order": 2},
                {"id": sid_a, "pin_order": 4},
            ], res
            # Check every pin_order in the DB: no duplicates, other owners' pins unmoved!
            db_pins = all_pins(database)
            assert db_pins == [
                ("other-unbound", 1),
                (sid_b, 2),
                ("other-agent", 3),
                (sid_a, 4),
            ], db_pins
            ranks = [r for _, r in db_pins]
            assert len(ranks) == len(set(ranks)), f"duplicate pin_order in DB: {db_pins}"

            # Listing an unowned ID must be refused (404) and change nothing.
            for foreign in ("other-unbound", "other-agent"):
                st, _ = req(server.url, "PATCH", "/v1/sessions/pinned-order",
                            {"session_ids": [sid_a, foreign]}, token=fx.token)
                assert st == 404, (foreign, st)
                assert all_pins(database) == db_pins, all_pins(database)
                st, _ = req(server.url, "PATCH", f"/v1/sessions/{foreign}",
                            {"name": "Tampered"}, token=fx.token)
                assert st == 404, (foreign, st)

            # 2. Rename, pin/unpin, and archive while a response is actively running (run_busy).
            hold_turn[0] = True
            with start(server, "Streaming turn", agent=fx.agent, token=fx.token) as (_, stream_resp):
                assert hold_started.wait(timeout=5), "upstream never started"
                st, d = req(server.url, "PATCH", f"/v1/sessions/{sid_a}",
                            {"name": "Renamed During Run", "archived": True, "pinned": False}, token=fx.token)
                assert st == 200 and d["name"] == "Renamed During Run" and d["archived"] is True and d["pinned"] is False, (st, d)
                release_stream.set()
                assert text_of(finish(events(stream_resp), "response.completed")) == "Finished after concurrent PATCH."

            # Verify DB persisted the concurrent PATCH.
            with closing(sqlite3.connect(database)) as db:
                row = db.execute("SELECT name, archived, pinned FROM sessions WHERE id=?", (sid_a,)).fetchone()
                assert row == ("Renamed During Run", 1, 0), row

        # 3. Unbound server sharing the same DB must NOT see or move agent-bound pins!
        with closing(sqlite3.connect(database)) as db, db:
            db.execute(
                "INSERT INTO sessions(id,number,name,summary,provider,provider_key,model,mode,origin,"
                "archived,pinned,pin_order,created_at,updated_at,last_message_at,status) "
                "VALUES('other-unbound-2',200,'Other Unbound 2','','ollama','ollama','tiny','chat','web',"
                "0,1,5,'2026-01-03T00:00:00.000Z','2026-01-03T00:00:00.000Z','2026-01-03T00:00:00.000Z','active')"
            )
            # Current DB pins: other-unbound(1), sid_b(2, bound), other-agent(3, bound), other-unbound-2(5)
        proc, base_url = start_unbound(binary, fx, "unboundtok")
        try:
            # Unbound server rejects agent-bound ID with 404 and leaves DB untouched.
            before = all_pins(database)
            st, _ = req(base_url, "PATCH", "/v1/sessions/pinned-order",
                        {"session_ids": ["other-unbound", sid_b]}, token="unboundtok")
            assert st == 404, st
            assert all_pins(database) == before, (before, all_pins(database))

            # Unbound server reorders its own two pins; agent-bound pins stay in slots 2 & 3,
            # no duplicate pin_orders, and agent-bound IDs are omitted from response.
            st, res = req(base_url, "PATCH", "/v1/sessions/pinned-order",
                          {"session_ids": ["other-unbound-2", "other-unbound"]}, token="unboundtok")
            assert st == 200, (st, res)
            assert res["pinned"] == [
                {"id": "other-unbound-2", "pin_order": 1},
                {"id": "other-unbound", "pin_order": 4},
            ], res
            after = all_pins(database)
            assert after == [
                ("other-unbound-2", 1),
                (sid_b, 2),
                ("other-agent", 3),
                ("other-unbound", 4),
            ], after
            ranks = [r for _, r in after]
            assert len(ranks) == len(set(ranks)), f"duplicate pin_order in DB: {after}"
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            proc.stdout.close()

    print("OK: pinned-order isolation across bound/unbound owners and concurrent PATCH while running")


if __name__ == "__main__":
    main()

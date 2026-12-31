"""Verify metadata-only request records in the stopped proxy's Go v17 store."""

from contextlib import closing
import json
import sqlite3
import sys

from proxy_fixture import Proxy


PROMPT = "a24-ledger-synthetic-prompt-must-not-be-stored"


def check(binary):
    with Proxy(binary) as p:
        issued = p.issue(name="ledger-fixture")
        caller, token = issued["caller"]["id"], issued["token"]
        payload = {"model": "tiny", "messages": [{"role": "user", "content": PROMPT}]}
        assert p.api("GET", "/local/models", token=token) == (
            200, {"data": [{"id": "tiny"}]},
        )
        assert p.api("POST", "/local/chat/completions", payload, token=token) == (
            200, {"echo": payload},
        )
        p.stop()

        path = p.root / "state" / "blood-proxy.sqlite3"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            assert db.execute("PRAGMA user_version").fetchone() == (17,)
            rows = db.execute(
                "SELECT seq,id,route,method,ltrim(path,'/'),outcome,data "
                "FROM requests WHERE caller=? ORDER BY seq", (caller,),
            ).fetchall()
            assert [(route, method, target, outcome)
                    for _, _, route, method, target, outcome, _ in rows] == [
                ("local", "GET", "models", "complete"),
                ("local", "POST", "chat/completions", "complete"),
            ]
            for seq, request_id, route, method, target, outcome, data in rows:
                assert seq > 0 and request_id
                assert PROMPT not in data, "prompt leaked into request metadata"
                record = json.loads(data)
                assert (record["id"], record["caller_id"], record["route"],
                        record["method"], record["path"].lstrip("/"),
                        record["outcome"], record["status"]) == (
                    request_id, caller, route, method, target, outcome, 200,
                )
                first_byte_ms = record["first_byte_ms"]
                assert type(first_byte_ms) is int and first_byte_ms >= 0, first_byte_ms

        for file in path.parent.glob(path.name + "*"):
            assert PROMPT.encode() not in file.read_bytes(), f"prompt leaked into {file.name}"


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: GET and POST persisted metadata only in the Go v17 proxy ledger")

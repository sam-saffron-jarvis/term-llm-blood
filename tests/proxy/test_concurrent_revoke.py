"""Revocation between serial requests does not create an audit pair for the denial."""
import json
import sqlite3
import sys
from contextlib import closing

from proxy_fixture import Proxy


def check(binary):
    with Proxy(binary) as p:
        revoked = p.issue(name="to-revoke")
        active = p.issue(name="keep-active")
        models = "/local/models"
        db_uri = (p.root / "state/blood-proxy.sqlite3").as_uri() + "?mode=ro"

        def counts():
            return db.execute("""
                SELECT (SELECT count(*) FROM requests),
                       (SELECT count(*) FROM money_history)
            """).fetchone()

        with closing(sqlite3.connect(db_uri, uri=True)) as db:
            assert counts() == (0, 0)
            status, _ = p.api("GET", models, token=revoked["token"])
            assert status == 200, status
            assert counts() == (1, 1)
            assert len(p.seen) == 1

            status, _ = p.api("DELETE", "/_proxy/api/callers", {"id": revoked["caller"]["id"]})
            assert status == 200, status
            assert counts() == (1, 1)

            status, _ = p.api("GET", models, token=revoked["token"])
            assert status == 401, status
            assert len(p.seen) == 1, "revoked caller reached upstream"
            assert counts() == (1, 1), "denial changed audit counts"

            status, _ = p.api("GET", models, token=active["token"])
            assert status == 200, status
            assert len(p.seen) == 2
            assert counts() == (2, 2)
            rows = db.execute("""
                SELECT r.outcome, r.data
                FROM requests r JOIN money_history m ON r.id = m.request_id
                ORDER BY r.seq
            """)
            assert [(outcome, json.loads(data)["caller_id"]) for outcome, data in rows] == [
                ("complete", revoked["caller"]["id"]),
                ("complete", active["caller"]["id"]),
            ]


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: revocation blocks the next request without changing audit counts")

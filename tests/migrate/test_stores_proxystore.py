"""Check native v17 proxy persistence using disposable loopback credentials."""

from contextlib import closing
import sqlite3
import sys

from proxy_fixture import Proxy


def check(binary):
    with Proxy(binary) as p:
        revoked = p.issue(name="to-revoke")
        remaining = p.issue(name="keep-active")
        revoked_id = revoked["caller"]["id"]
        remaining_id = remaining["caller"]["id"]
        status, _ = p.api("DELETE", "/_proxy/api/callers", {"id": revoked_id})
        assert status == 200, status
        p.stop()

        path = p.root / "state" / "blood-proxy.sqlite3"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            assert db.execute("PRAGMA user_version").fetchone() == (17,)
            assert db.execute("SELECT count(*) FROM configuration").fetchone() == (1,)
            assert db.execute("SELECT count(*) FROM callers").fetchone() == (2,)
            assert set(db.execute("SELECT id, revoked FROM callers")) == {
                (revoked_id, 1), (remaining_id, 0),
            }
            assert db.execute("SELECT count(*) FROM grants").fetchone() == (2,)
            assert set(db.execute("SELECT caller, route FROM grants")) == {
                (revoked_id, "local"), (remaining_id, "local"),
            }

        secrets = (p.admin, p.key, revoked["token"], remaining["token"])
        for file in path.parent.glob(path.name + "*"):
            raw = file.read_bytes()
            assert all(secret.encode() not in raw for secret in secrets), (
                f"plaintext fixture credential in {file.name}"
            )

        p.start()
        status, _ = p.api("GET", "/local/models", token=revoked["token"])
        assert status == 401, status
        status, response = p.api("GET", "/local/models", token=remaining["token"])
        assert status == 200, status
        assert response == {"data": [{"id": "tiny"}]}, "unexpected models response"


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: Go-compatible proxy state persisted across restart")

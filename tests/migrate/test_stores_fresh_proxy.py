"""Check the on-disk proxy schema created by the CLI and a fresh loopback serve."""

from contextlib import closing
import json
import sqlite3
import sys
import time

from stores_fixture import Lab
from proxy_fixture import Proxy


def tables(db):
    return {name for name, in db.execute("SELECT name FROM main.sqlite_schema WHERE type='table'")}


def check(binary):
    with Lab(binary) as l, Proxy(binary) as p:
        l.init("proxy")
        with closing(sqlite3.connect(l.path)) as db:
            expected_tables = tables(db)
            assert db.execute("PRAGMA user_version").fetchone() == (17,)
            assert db.execute("SELECT revision FROM configuration").fetchall() == [(0,)]
        issued = p.issue(name="a22-fixture")
        caller, token = issued["caller"]["id"], issued["token"]
        providers = p.discovery(token)["providers"]
        assert [(provider["id"], [r["name"] for r in provider["routes"]])
                for provider in providers] == [("openai", ["local"])]
        assert p.api("GET", "/local/models", token=token) == (200, {"data": [{"id": "tiny"}]})
        time.sleep(1)  # Allow the request ledger to flush its asynchronous batch.
        p.stop()

        with closing(sqlite3.connect(p.root / "state/blood-proxy.sqlite3")) as db:
            assert db.execute("PRAGMA user_version").fetchone() == (17,)
            [(revision, data)] = db.execute("SELECT revision,data FROM configuration WHERE id=1")
            assert revision >= 0 and isinstance(json.loads(data), dict)
            assert db.execute("SELECT id,name,revoked FROM callers").fetchall() == [
                (caller, "a22-fixture", 0)]
            assert db.execute("SELECT caller,route FROM grants").fetchall() == [(caller, "local")]
            [(data,)] = db.execute(
                "SELECT data FROM requests WHERE caller=? AND route='local' "
                "AND method='GET' AND ltrim(path,'/')='models'", (caller,))
            assert isinstance(json.loads(data), dict)
            indexes = {row[1] for row in db.execute("PRAGMA index_list(requests)")}
            assert {"requests_time", "requests_caller", "requests_route", "requests_method",
                    "requests_outcome", "requests_paths"} <= indexes
            actual_tables = tables(db)
            assert not any(name.startswith(("blood_", "proxy_")) for name in actual_tables)
            assert actual_tables == expected_tables, actual_tables ^ expected_tables
            with closing(sqlite3.connect(l.path)) as copy:
                db.backup(copy)

        result = l.check("proxy")
        assert result.returncode == 0, (result.stdout, result.stderr)


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: fresh proxy uses the Go v17 schema")

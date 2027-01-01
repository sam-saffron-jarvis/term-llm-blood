"""Burst loopback calls must leave one complete, unique audit pair per reply."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
import sys
from threading import Barrier

from proxy_fixture import Proxy


CONCURRENCY = 6
TOTAL = 48


def check(binary):
    with Proxy(binary) as p:
        callers = [p.issue(f"burst-{i}") for i in range(3)]
        caller_ids = [caller["caller"]["id"] for caller in callers]
        assert len(set(caller_ids)) == len(callers)
        expected = Counter(caller_ids[i % len(callers)] for i in range(TOTAL))
        start = Barrier(CONCURRENCY, timeout=10)

        def request(i):
            token = callers[i % len(callers)]["token"]
            body = {"model": "tiny", "messages": [{"role": "user", "content": str(i)}]}
            start.wait()
            status, reply = p.api("POST", "/local/chat/completions", body, token=token)
            assert status == 200, (i, status)
            assert reply == {"echo": body}, i

        with ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
            for offset in range(0, TOTAL, CONCURRENCY):
                list(pool.map(request, range(offset, offset + CONCURRENCY)))

        # Inspect the live WAL without polling or stopping the proxy: reply EOF
        # must already have a durable completion pair.
        path = p.root / "state" / "blood-proxy.sqlite3"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            rows = db.execute("SELECT seq,id,caller,outcome,data FROM requests").fetchall()
            money_rows = db.execute("SELECT request_id,data FROM money_history").fetchall()

        assert len(rows) == len(money_rows) == TOTAL, (len(rows), len(money_rows))
        assert len({seq for seq, *_ in rows}) == TOTAL
        assert len({request_id for _, request_id, *_ in rows}) == TOTAL
        assert Counter(row[2] for row in rows) == expected
        money_by_id = dict(money_rows)
        assert money_by_id.keys() == {row[1] for row in rows}
        for seq, request_id, caller_id, outcome, raw in rows:
            assert seq > 0 and request_id and outcome == "complete"
            record = json.loads(raw)
            money = json.loads(money_by_id[request_id])
            assert (record["id"], record["caller_id"], record["outcome"], record["status"]) == (
                request_id, caller_id, "complete", 200,
            )
            assert money["DeviceID"] == caller_id and money["Money"] == record["money"]

        seen = Counter(json.loads(raw)["messages"][0]["content"] for _, _, _, raw in p.seen)
        assert seen == Counter(str(i) for i in range(TOTAL)), seen


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: 48 burst replies, upstream calls, and unique complete audit pairs")

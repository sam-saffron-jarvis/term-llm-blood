"""Exercise proxy request history cursors and export on a fresh loopback proxy."""

import json
import sys
import time

from proxy_fixture import Proxy


HISTORY = "/_proxy/api/requests"


def check(binary):
    with Proxy(binary) as proxy:
        issued = proxy.issue(name="pages-fixture")
        token = issued["token"]
        for i in range(52):
            status, _ = proxy.api("GET", "/local/models", token=token)
            assert status == 200, f"forwarded GET {i + 1}: HTTP {status}"
        assert len(proxy.seen) == 52, "expected exactly 52 upstream calls"

        def history(path):
            status, page = proxy.api("GET", path)
            assert status == 200, f"{path}: HTTP {status}"
            encoded = json.dumps(page)
            if any(secret in encoded for secret in (proxy.admin, proxy.key, token)):
                raise AssertionError("history response exposed a synthetic credential")
            assert isinstance(page, dict) and {"requests", "next"} <= page.keys()
            return page

        # Wait for the last completed forward to become visible in the ledger.
        deadline = time.monotonic() + 5
        while True:
            first = history(HISTORY)
            rows = first["requests"]
            if rows and rows[0]["seq"] == 52 and rows[0]["status"] == 200:
                break
            assert time.monotonic() < deadline, "last forwarded GET missing from history"
            time.sleep(0.05)

        assert len(rows) == 50
        assert type(first["next"]) is int and first["next"] == rows[-1]["seq"] == 3
        second = history(f"{HISTORY}?before={first['next']}")
        assert len(second["requests"]) == 2
        assert type(second["next"]) is int and second["next"] == 0

        combined = rows + second["requests"]
        assert [row["seq"] for row in combined] == list(range(52, 0, -1))
        assert len({row["id"] for row in combined if row["id"]}) == 52
        assert all(row["method"] == "GET" and row["status"] == 200
                   and row["caller_id"] == issued["caller"]["id"] for row in combined)

        exported = history(f"{HISTORY}/export")
        assert exported["requests"] == combined, "export differs from combined pages"
        assert type(exported["next"]) is int and exported["next"] == 0


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: proxy request history pages and export")

"""An upstream 429 is masked and recorded, not retried by the native proxy."""

import sys
import time

from proxy_fixture import Proxy


def check(binary):
    proxy = Proxy(binary)
    hits = []
    upstream_marker = b'{"error":"synthetic upstream throttle details"}'

    class ThrottleOnce(proxy.up.RequestHandlerClass):
        def do_GET(self):
            hits.append(self.path)
            if len(hits) == 1:
                self.send_response(429)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(upstream_marker)))
                self.send_header("Retry-After", "0")
                self.end_headers()
                self.wfile.write(upstream_marker)
            else:
                super().do_GET()

    proxy.up.RequestHandlerClass = ThrottleOnce
    with proxy as p:
        issued = p.issue(name="retry-fixture")
        token = issued["token"]
        status, body = p.api("GET", "/local/models", token=token)
        assert status == 429, status
        assert body == {"error": "proxy request unavailable or not permitted"}, "429 was not masked"
        assert hits == ["/v1/models"], hits

        status, body = p.api("GET", "/local/models", token=token)
        assert status == 200, status
        assert body == {"data": [{"id": "tiny"}]}

        deadline = time.monotonic() + 3
        while True:
            status, page = p.api("GET", "/_proxy/api/requests")
            assert status == 200, status
            rows = page["requests"]
            if (len(rows) >= 2 and all(row["ended"] > 0 for row in rows)) or time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        assert hits == ["/v1/models", "/v1/models"], hits
        outcomes = [(row["status"], row["outcome"]) for row in rows]
        assert outcomes == [(200, "complete"), (429, "error")], outcomes
        assert rows[0]["seq"] > rows[1]["seq"] > 0
        assert rows[0]["id"] != rows[1]["id"]
        for row in rows:
            assert row["method"] == "GET" and row["path"].lstrip("/") == "models"
            assert row["route"] == "local" and row["caller_id"] == issued["caller"]["id"]
            assert row["ended"] >= row["started"] > 0


if __name__ == "__main__":
    check(sys.argv[1])

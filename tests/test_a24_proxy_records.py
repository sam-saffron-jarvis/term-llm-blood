"""Check that completed forwards appear in both admin views without wire data."""

import json
import sys
import time

from proxy_fixture import Proxy


def check(binary):
    with Proxy(binary) as p:
        issued = p.issue(name="records-fixture")
        caller, token = issued["caller"], issued["token"]
        marker = "a24-synthetic-forward-payload-marker"
        payload = {"model": "synthetic-model", "messages": [{"role": "user", "content": marker}]}
        assert p.api("GET", "/local/models", token=token) == (200, {"data": [{"id": "tiny"}]})
        assert p.api("POST", "/local/chat/completions", payload, token) == (200, {"echo": payload})

        assert [(method, path) for method, path, _, _ in p.seen] == [
            ("GET", "/v1/models"), ("POST", "/v1/chat/completions"),
        ]
        for _, _, headers, _ in p.seen:
            assert {k.lower(): v for k, v in headers.items()}.get("authorization") == "Bearer " + p.key
        assert not p.seen[0][3] and json.loads(p.seen[1][3]) == payload

        base = "/_proxy/api/requests"
        for attempt in range(40):
            status, page = p.api("GET", base)
            assert status == 200, (base, status)
            if len(page["requests"]) >= 2 or attempt == 39:
                break
            time.sleep(0.05)
        status, export = p.api("GET", base + "/export")
        assert status == 200, (base + "/export", status)

        for result in (page, export):
            serialized = json.dumps(result)
            for forbidden in (marker, token, p.key, p.admin, '"echo"', '"messages"',
                              '"tiny"', '"authorization"', '"content-type"',
                              '"headers"', '"request_headers"', '"response_headers"',
                              '"body"', '"request_body"', '"response_body"', '"money"'):
                assert forbidden.lower() not in serialized.lower(), "wire data or pricing in history"
            assert type(result["next"]) is int and result["next"] == 0
            rows = result["requests"]
            assert [(r["method"], r["path"].lstrip("/")) for r in rows] == [
                ("POST", "chat/completions"), ("GET", "models"),
            ]
            post, get = rows
            assert post["seq"] > get["seq"] > 0
            assert post["id"] != get["id"]
            assert post["sent"] == len(p.seen[1][3]) and get["sent"] == 0
            for row in rows:
                assert row["id"] and row["route"] == "local" and row["local_prefix"] == "/local/"
                assert row["caller_id"] == caller["id"] and row["caller_name"] == "records-fixture"
                assert row["status"] == 200 and row["outcome"] == "complete"
                assert row["received"] > 0 and row["ended"] >= row["started"] > 0
        assert page == export


if __name__ == "__main__":
    check(sys.argv[1])

"""Loopback regression test for the forwarding body limit and admin exemption."""
import http.client
import json
import sys

from proxy_fixture import Proxy


def completion(content):
    return {"model": "tiny", "messages": [{"role": "user", "content": content}]}


def main(binary):
    limit = 256
    with Proxy(binary, flags=["--max-body-bytes", str(limit)]) as p:
        token = p.issue()["token"]
        path = "/local/chat/completions"
        small = completion("hello")
        large = completion("x" * limit)
        assert len(json.dumps(small).encode()) < limit < len(json.dumps(large).encode())

        status, response = p.api("POST", path, small, token=token)
        assert status == 200, status
        assert response == {"echo": small}, "small request was not echoed"
        assert len(p.seen) == 1, "small request must reach upstream once"
        method, upstream_path, _, raw = p.seen[0]
        assert (method, upstream_path) == ("POST", "/v1/chat/completions")
        assert json.loads(raw) == small, "small request changed in transit"

        status, _ = p.api("POST", path, large, token=token)
        assert status == 413, status
        assert len(p.seen) == 1, "oversized request reached upstream"

        # Pad valid admin JSON without relying on any caller-name length limit.
        admin_body = b" " * limit + json.dumps({
            "name": "after-limit", "revision": p.state()["revision"],
            "providers": ["openai"],
        }).encode()
        conn = http.client.HTTPConnection("127.0.0.1", p.port, timeout=5)
        try:
            conn.request("POST", "/_proxy/api/callers", admin_body, {
                "Authorization": "Bearer " + p.admin,
                "Content-Type": "application/json",
            })
            response = conn.getresponse()
            body = response.read()
            assert response.status == 201, response.status
            assert json.loads(body).get("token"), "admin caller creation returned no token"
        finally:
            conn.close()
        assert len(p.seen) == 1, "unexpected upstream request"


if __name__ == "__main__":
    main(sys.argv[1])

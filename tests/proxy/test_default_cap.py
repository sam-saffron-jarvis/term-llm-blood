"""The default proxy caps decoded chunked uploads, not admin JSON."""
import http.client
import json
import sys
from contextlib import closing

from proxy_fixture import Proxy


def post(proxy, path, token, payload, chunked=False):
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
    body = (payload[i:i + 64] for i in range(0, len(payload), 64)) if chunked else payload
    with closing(http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=5)) as conn:
        conn.request("POST", path, body, headers, encode_chunked=chunked)
        response = conn.getresponse()
        return response.status, response.read()


def main(binary):
    limit = 256
    route = "/local/chat/completions"
    small = {"model": "tiny", "messages": [{"role": "user", "content": "hello"}]}
    large = {"model": "tiny", "messages": [{"role": "user", "content": "x" * limit}]}
    small_body, large_body = (json.dumps(obj).encode() for obj in (small, large))
    assert 64 < len(small_body) < limit < len(large_body)

    with Proxy(binary, flags=["--max-body-bytes", str(limit)]) as proxy:
        token = proxy.issue()["token"]
        status, body = post(proxy, route, token, small_body, chunked=True)
        assert status == 200, status
        assert json.loads(body) == {"echo": small}
        assert len(proxy.seen) == 1, "small upload must reach upstream once"

        status, _ = post(proxy, route, token, large_body, chunked=True)
        assert status == 413, status
        assert len(proxy.seen) == 1, "oversized upload reached upstream"

        # Use legal JSON whitespace to exceed the route cap without changing the schema.
        admin_body = b" " * limit + json.dumps({
            "name": "after-cap", "revision": proxy.state()["revision"],
            "providers": ["openai"],
        }).encode()
        status, body = post(proxy, "/_proxy/api/callers", proxy.admin, admin_body)
        assert status == 201, status
        assert json.loads(body).get("token"), "admin caller creation returned no token"
        assert len(proxy.seen) == 1, "unexpected upstream request"


if __name__ == "__main__":
    main(sys.argv[1])

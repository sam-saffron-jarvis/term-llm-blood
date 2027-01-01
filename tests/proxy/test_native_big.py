"""An ordinary below-limit 256 KiB JSON POST survives native forwarding."""
import http.client
import json
import sys

from proxy_fixture import Proxy


def main(binary):
    size = 256 * 1024
    limit = 512 * 1024
    payload = {"model": "tiny", "messages": [{"role": "user", "content": ""}]}
    overhead = len(json.dumps(payload).encode())
    pattern = "".join(f"{n:08x}" for n in range(size // 8))
    payload["messages"][0]["content"] = pattern[:size - overhead]
    body = json.dumps(payload).encode()
    expected = json.dumps({"echo": payload}).encode()
    assert len(body) == size < limit

    p = Proxy(binary, flags=["--max-body-bytes", str(limit)])
    p.env["TERM_PROXY_NATIVE"] = "1"
    with p:
        token = p.issue()["token"]
        conn = http.client.HTTPConnection("127.0.0.1", p.port, timeout=5)
        try:
            conn.request("POST", "/local/chat/completions", body, {
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
            })
            response = conn.getresponse()
            assert response.status == 200, response.status
            echoed = response.read()
            assert len(echoed) == len(expected), (len(echoed), len(expected))
            assert echoed == expected, "echo bytes changed in transit"
        finally:
            conn.close()

        assert len(p.seen) == 1, "expected exactly one upstream request"
        method, path, headers, raw = p.seen[0]
        assert (method, path) == ("POST", "/v1/chat/completions")
        lengths = [value for name, value in headers.items() if name.lower() == "content-length"]
        assert lengths == [str(size)], "incorrect upstream Content-Length"
        assert len(raw) == size, len(raw)
        assert raw == body, "request bytes changed in transit"


if __name__ == "__main__":
    main(sys.argv[1])

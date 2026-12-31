import sys

from proxy_fixture import Proxy


def main():
    with Proxy(sys.argv[1]) as p:
        caller_token = p.issue()["token"]
        assert caller_token != p.key, "fixture credentials must be distinct"

        status, response = p.api("GET", "/local/models", token=caller_token)
        assert status == 200, f"expected HTTP 200, got {status}"
        assert response == {"data": [{"id": "tiny"}]}, "unexpected models response"

        assert len(p.seen) == 1, "expected exactly one upstream request"
        method, path, headers, body = p.seen[0]
        assert (method, path, body) == ("GET", "/v1/models", b"")
        authorization = [
            value for name, value in headers.items() if name.lower() == "authorization"
        ]
        assert authorization == [f"Bearer {p.key}"], "wrong upstream authorization"


if __name__ == "__main__":
    main()

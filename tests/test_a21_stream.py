"""Check that the proxy preserves the fixture's complete SSE frames."""

import sys

from proxy_fixture import Proxy


def main(binary):
    with Proxy(binary) as p:
        token = p.issue()["token"]
        status, body = p.api(
            "POST",
            "/local/chat/completions",
            body={
                "model": "tiny",
                "messages": [{"role": "user", "content": "hello"}],
                "stream": True,
            },
            token=token,
        )
        assert status == 200, status
        assert body == "data: hello\n\ndata: [DONE]\n\n", repr(body)


if __name__ == "__main__":
    main(sys.argv[1])

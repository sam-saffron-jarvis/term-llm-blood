"""Exercise the native proxy's global forward limit over loopback."""
import http.client
import json
import sys
import threading
import time
from contextlib import ExitStack

from proxy_fixture import Proxy


class ReleaseGate(threading.Event):
    def wait(self, timeout=None):
        # Only the test may finish the fixture's streams; its fallback timer
        # could otherwise free a slot while the third request is in flight.
        return super().wait()


def main():
    p = Proxy(sys.argv[1], flags=("--max-concurrent", "2"))
    p.env["TERM_PROXY_NATIVE"] = "1"
    p.gate = ReleaseGate()
    with p, ExitStack() as stack:
        token = p.issue()["token"]
        headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
        streams = []
        try:
            for _ in range(2):
                conn = http.client.HTTPConnection("127.0.0.1", p.port, timeout=5)
                stack.callback(conn.close)
                conn.request("POST", "/local/chat/completions",
                             json.dumps({"stream": True}), headers)
                response = stack.enter_context(conn.getresponse())
                assert response.status == 200, response.status
                assert response.getheader("Content-Type", "").startswith("text/event-stream")
                assert response.read(len(b"data: hello\n\n")) == b"data: hello\n\n"
                streams.append(response)

            status, _ = p.api("GET", "/local/models", token=token)
            assert status == 503, status
            assert [path for _, path, _, _ in p.seen] == ["/v1/chat/completions"] * 2
        finally:
            p.gate.set()

        for response in streams:
            assert response.read() == b"data: [DONE]\n\n"

        # EOF can reach the client just before the server returns its permit.
        deadline = time.monotonic() + 2
        while True:
            status, data = p.api("GET", "/local/models", token=token)
            if status != 503 or time.monotonic() >= deadline:
                break
            time.sleep(0.02)
        assert status == 200, status
        assert data == {"data": [{"id": "tiny"}]}


if __name__ == "__main__":
    main()

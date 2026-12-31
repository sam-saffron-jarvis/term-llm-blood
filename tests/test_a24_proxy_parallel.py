"""An idle SSE response must not block its caller or another caller."""
import http.client
import sys
import time

from proxy_fixture import Proxy


def main(binary):
    with Proxy(binary) as proxy:
        owner = proxy.issue(name="stream-caller")["token"]
        other = proxy.issue(name="other-caller")["token"]
        stream = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=5)
        first_event = b"data: hello\n\n"
        proxy.gate.clear()
        # Start before the POST so the fixture's four-second gate wait
        # cannot have expired by the time both GETs finish.
        deadline = time.monotonic() + 4
        try:
            stream.request(
                "POST", "/local/chat/completions", '{"stream":true}',
                {"Authorization": "Bearer " + owner, "Content-Type": "application/json"},
            )
            with stream.getresponse() as response:
                assert response.status == 200, response.status
                assert response.headers.get_content_type() == "text/event-stream"
                assert response.read(len(first_event)) == first_event
                assert time.monotonic() < deadline, "initial SSE event arrived after gate deadline"

                for caller, token in (("second", other), ("streaming", owner)):
                    result = proxy.api("GET", "/local/models", token=token)
                    assert time.monotonic() < deadline, f"{caller} caller waited for SSE to finish"
                    assert result == (200, {"data": [{"id": "tiny"}]}), (caller, result)

                proxy.gate.set()
                assert response.read() == b"data: [DONE]\n\n"
        finally:
            proxy.gate.set()
            stream.close()


if __name__ == "__main__":
    main(sys.argv[1])

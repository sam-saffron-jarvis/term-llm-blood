#!/usr/bin/env python3
"""Run: python3 -B tests/serve/test_web_session_stream.py /absolute/path/to/term-llm."""

import http.client
import json
import sys

from web_chat_fixture import Chat, payload


def check(binary):
    with Chat(binary) as c:
        c.delay = .5
        conn = http.client.HTTPConnection("127.0.0.1", c.w.port, timeout=6)
        try:
            conn.request(
                "POST", "/ui/v1/responses", json.dumps(payload("stream this")),
                {"Content-Type": "application/json", "Accept": "text/event-stream"},
            )
            response = conn.getresponse()
            assert response.status == 200, response.status
            assert response.getheader("Content-Type", "").split(";", 1)[0] == "text/event-stream"
            for line in iter(response.readline, b""):
                if not line.startswith(b"data: "):
                    continue
                data = line[6:].strip()
                assert data != b"[DONE]", "stream ended before any text delta"
                event = json.loads(data)
                if event["type"] == "response.output_text.delta":
                    assert not c.finished.is_set(), "first delta arrived after the provider's second write began"
                    assert event["delta"], event
                    break
            else:
                raise AssertionError("stream closed before any text delta")

            remaining = [line[6:].strip() for line in response.read().splitlines()
                         if line.startswith(b"data: ")]
            assert c.finished.is_set(), "stream closed before the provider's second write"
            assert remaining and remaining[-1] == b"[DONE]", remaining
            events = [json.loads(data) for data in remaining[:-1]]
            assert any(event["type"] == "response.completed" for event in events), events
        finally:
            conn.close()


if __name__ == "__main__":
    check(sys.argv[1])
    print("OK: first SSE text delta arrives before the provider's second chunk")

"""Meter a final Chat Completions SSE chunk that still contains choices."""

from contextlib import closing
from http.client import HTTPConnection
import json
import sys
import time

from proxy_fixture import Proxy


SSE = (
    b'data: {"id":"synthetic-a27","object":"chat.completion.chunk","model":"tiny",'
    b'"choices":[{"index":0,"delta":{"content":"hello"},"finish_reason":null}],"usage":null}\n\n'
    b'data: {"id":"synthetic-a27","object":"chat.completion.chunk","model":"tiny",'
    b'"choices":[{"index":0,"delta":{},"finish_reason":"stop"}],'
    b'"usage":{"prompt_tokens":17,"completion_tokens":5,"total_tokens":22}}\n\n'
    b'data: [DONE]\n\n'
)


def check(binary):
    p = Proxy(binary,meter=True)

    class Up(p.up.RequestHandlerClass):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            if self.path != "/v1/chat/completions" or self.headers.get("Authorization") != "Bearer " + p.key:
                return self.send_error(400)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(SSE)))
            self.end_headers()
            self.wfile.write(SSE)

    p.up.RequestHandlerClass = Up
    with p:
        token = p.issue()["token"]
        body = {"model": "tiny", "messages": [{"role": "user", "content": "test"}],
                "stream": True, "stream_options": {"include_usage": True}}
        with closing(HTTPConnection("127.0.0.1", p.port, timeout=5)) as conn:
            conn.request("POST", "/local/chat/completions", json.dumps(body),
                         {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
            response = conn.getresponse()
            assert response.status == 200, response.status
            assert response.headers.get_content_type() == "text/event-stream"
            assert response.read() == SSE, "proxy changed the SSE body"

        for _ in range(100):
            status, history = p.api("GET", "/_proxy/api/requests")
            assert status == 200, status
            rows = [row for row in history["requests"] if row["method"] == "POST" and row["route"] == "local"]
            if rows:
                break
            time.sleep(0.05)
        assert len(rows) == 1, "expected one stored chat request"
        usage = rows[0]["usage"]["usage"]
        for key, expected in {"input": 17, "output": 5, "total": 22}.items():
            actual = usage.get(key)
            assert type(actual) is int and actual == expected, (key, actual)


if __name__ == "__main__":
    check(sys.argv[1])

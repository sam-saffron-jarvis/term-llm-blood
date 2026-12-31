"""Meter a terminal Chat Completions SSE event beyond the 512 KiB prefix."""
from contextlib import closing
from http.client import HTTPConnection
import json
import sys
import time

from proxy_fixture import Proxy


def event(choices, usage=None):
    chunk = {"id": "chatcmpl-large", "object": "chat.completion.chunk", "model": "tiny",
             "choices": choices, "usage": usage}
    return b"data: " + json.dumps(chunk).encode() + b"\n\n"


def check(binary):
    p = Proxy(binary,meter=True)
    prefix = [event([{"index": 0, "delta": {"content": f"{i:04d}:" + "x" * 1024},
                      "finish_reason": None}]) for i in range(512)]
    prefix.append(event([{"index": 0, "delta": {}, "finish_reason": "stop"}]))
    assert sum(map(len, prefix)) > 512 * 1024
    counts = {"prompt_tokens": 37, "completion_tokens": 1234, "total_tokens": 1271}
    chunks = prefix + [event([], counts), b"data: [DONE]\n\n"]
    expected = b"".join(chunks)

    class Up(p.up.RequestHandlerClass):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            if self.path != "/v1/chat/completions" or self.headers.get("Authorization") != "Bearer " + p.key:
                return self.send_error(400)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(expected)))
            self.end_headers()
            for chunk in chunks:
                self.wfile.write(chunk)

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
            assert response.read() == expected, "proxy changed or truncated the large SSE body"
        for _ in range(80):
            status, history = p.api("GET", "/_proxy/api/requests?method=POST")
            assert status == 200, status
            rows = history["requests"]
            if rows and rows[0].get("ended"):
                break
            time.sleep(0.05)
        row, = rows
        usage = (row.get("usage") or {}).get("usage") or {}
        actual = tuple(usage.get(key) for key in ("input", "output", "total"))
        assert actual == (37, 1234, 1271) and all(type(n) is int for n in actual), actual

if __name__ == "__main__":
    check(sys.argv[1])

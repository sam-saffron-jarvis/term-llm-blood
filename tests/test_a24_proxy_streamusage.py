"""Check that split Responses SSE is forwarded verbatim and metered safely."""

from contextlib import closing
from http.client import HTTPConnection
import json
import sys
import time

from proxy_fixture import Proxy


CHUNKS = (
    b'event: response.output_text.delta\r\ndata: {"type":"response.output_text.delta",',
    b'"delta":"synthetic-a24-delta"}\r\n\r\nevent: response.completed\r\nda',
    b'ta: {"type":"response.com',
    b'pleted","response":{"status":"completed","usage":{"input_tokens":1',
    b'7,"output_tokens":5,"total_tokens":22,"extra":"synthetic-a24-extra"}}}\r\n\r',
    b'\n',
)


def check(binary):
    p = Proxy(binary,meter=True)

    class Up(p.up.RequestHandlerClass):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            if self.path != "/v1/responses" or self.headers.get("Authorization") != "Bearer " + p.key:
                return self.send_error(400)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for chunk in CHUNKS:
                self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                self.wfile.flush()
                time.sleep(0.02)
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()

    p.up.RequestHandlerClass = Up
    p.cfg.write_text(p.cfg.read_text().replace("POST =/chat/completions", "POST =/responses"))
    with p:
        token = p.issue()["token"]
        with closing(HTTPConnection("127.0.0.1", p.port, timeout=5)) as conn:
            conn.request("POST", "/local/responses", json.dumps({"stream": True, "input": "synthetic-a24-input"}),
                         {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
            response = conn.getresponse()
            assert response.status == 200, response.status
            assert response.headers.get_content_type() == "text/event-stream"
            assert response.read() == b"".join(CHUNKS), "proxy changed the SSE body"

        for _ in range(100):
            status, history = p.api("GET", "/_proxy/api/requests")
            assert status == 200, status
            rows = [row for row in history["requests"] if row["method"] == "POST" and row["route"] == "local"]
            if rows:
                break
            time.sleep(0.05)
        [row] = rows
        usage = row["usage"]["usage"]
        for key, value in {"input": 17, "output": 5, "total": 22}.items():
            assert type(usage[key]) is int and usage[key] == value, usage
        assert "synthetic-a24-" not in json.dumps(history), "admin history leaked payload"


if __name__ == "__main__":
    check(sys.argv[1])

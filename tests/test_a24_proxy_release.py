"""A caller can reuse all four transfer slots after dropping partial SSE."""
import http.client
import queue
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing

from proxy_fixture import Proxy

def check(binary):
    with Proxy(binary,flags=["--max-concurrent","4"]) as p:
        token = p.issue()["token"]
        p.gate.clear()
        normal_gate = threading.Event()
        arrived = queue.Queue()
        partial = b"data: hello\n\n"

        class Upstream(p.up.RequestHandlerClass):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                if self.headers.get("Authorization") != "Bearer " + p.key:
                    return self.send_error(401)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(partial)
                self.wfile.flush()
                p.gate.wait(20)  # Never finish a stream during the recovery check.

            def do_GET(self):
                arrived.put(None)
                if normal_gate.wait(8):
                    super().do_GET()

        p.up.RequestHandlerClass = Upstream
        with ExitStack() as streams:
            for _ in range(4):
                conn = streams.enter_context(closing(http.client.HTTPConnection(
                    "127.0.0.1", p.port, timeout=3)))
                conn.request("POST", "/local/chat/completions", '{"stream":true}',
                             {"Authorization": "Bearer " + token,
                              "Content-Type": "application/json"})
                response = streams.enter_context(conn.getresponse())
                assert response.status == 200, response.status
                assert response.read(len(partial)) == partial
        # Downstream sockets are closed; upstream streams are still gated.
        deadline = time.monotonic() + 4

        def normal():
            while True:
                status, body = p.api("GET", "/local/models", token=token)
                if status not in (429, 503) or time.monotonic() >= deadline:
                    return status, body
                time.sleep(0.015)

        with ThreadPoolExecutor(max_workers=4) as workers:
            requests = [workers.submit(normal) for _ in range(4)]
            try:
                for _ in requests:
                    arrived.get(timeout=max(0, deadline - time.monotonic()))
            finally:
                normal_gate.set()
            for request in requests:
                assert request.result(timeout=5) == (200, {"data": [{"id": "tiny"}]})


if __name__ == "__main__":
    check(sys.argv[1])

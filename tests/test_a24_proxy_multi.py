"""Eight overlapping completions must preserve response and caller isolation."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import sys
import threading
import time

from proxy_fixture import Proxy


COMPLETIONS = "/local/chat/completions"
HISTORY = "/_proxy/api/requests"


def main(binary):
    with Proxy(binary) as proxy:
        callers = [proxy.issue(name=f"multi-{i}") for i in range(2)]
        start = threading.Barrier(8, timeout=4)
        upstream = threading.Barrier(8, timeout=3)
        handler = proxy.up.RequestHandlerClass
        echo_post = handler.do_POST

        def overlapping_post(request):
            # A client-side barrier alone would let a serial proxy pass.
            try:
                upstream.wait()
            except threading.BrokenBarrierError:
                request.send_error(503, "Eight requests did not overlap upstream")
                return
            echo_post(request)

        handler.do_POST = overlapping_post

        def complete(i):
            body = {"model": "tiny", "messages": [
                {"role": "user", "content": f"synthetic completion {i}"},
            ]}
            start.wait()
            response = proxy.api("POST", COMPLETIONS, body, token=callers[i % 2]["token"])
            assert response == (200, {"echo": body}), (i, response)

        with ThreadPoolExecutor(max_workers=8) as workers:
            list(workers.map(complete, range(8)))
        assert len(proxy.seen) == 8

        deadline = time.monotonic() + 2
        while True:
            status, page = proxy.api("GET", HISTORY)
            assert status == 200, status
            records = page["requests"]
            if len(records) >= 8 or time.monotonic() >= deadline:
                break
            time.sleep(0.02)
        assert len(records) == 8, len(records)
        assert all(r["method"] == "POST" and r["status"] == 200 for r in records)
        assert len({r["id"] for r in records}) == 8
        expected = Counter({(issued["caller"]["id"], f"multi-{i}"): 4
                            for i, issued in enumerate(callers)})
        assert Counter((r["caller_id"], r["caller_name"]) for r in records) == expected


if __name__ == "__main__":
    main(sys.argv[1])

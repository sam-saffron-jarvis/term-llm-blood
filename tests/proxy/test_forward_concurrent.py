"""Loopback regression for serve proxy --max-concurrent admission."""
from concurrent.futures import ThreadPoolExecutor
from queue import Empty, Queue
from threading import Event
import sys

from proxy_fixture import Proxy


def main(binary):
    p = Proxy(binary, flags=['--max-concurrent', '2'])
    entered = Queue()
    release = Event()

    class GatedUpstream(p.up.RequestHandlerClass):
        def do_GET(self):
            entered.put(None)
            if not release.wait(10):
                self.send_error(504)
                return
            super().do_GET()

    p.up.RequestHandlerClass = GatedUpstream
    with p:
        token = p.issue()['token']

        def request():
            return p.api('GET', '/local/models', token=token)

        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = [pool.submit(request) for _ in range(2)]
            try:
                try:
                    for _ in pending:
                        entered.get(timeout=4)
                except Empty as exc:
                    raise AssertionError('both requests must reach the gated upstream') from exc
                status, _ = request()
                assert status == 503, status
                assert entered.empty(), 'rejected request reached the upstream'
            finally:
                release.set()

            expected = (200, {'data': [{'id': 'tiny'}]})
            for result in pending:
                assert result.result(timeout=5) == expected
            assert request() == expected, 'capacity did not return after release'

    print('ok: max-concurrent=2 rejects a third request and recovers')


if __name__ == '__main__':
    main(sys.argv[1])

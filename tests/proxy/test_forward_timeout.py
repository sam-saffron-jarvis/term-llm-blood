"""Loopback regression: a pre-header timeout is not retried or left in flight."""
import sys
import threading
import time

from proxy_fixture import Proxy


def main():
    p = Proxy(sys.argv[1], flags=['--request-timeout', '300ms'])
    upstream = p.up.RequestHandlerClass
    release = threading.Event()
    slow_done = threading.Event()
    attempts = []

    class Upstream(upstream):
        def do_GET(self):
            attempts.append((self.command, self.path))
            try:
                # Keep the slow request waiting for headers during the follow-up.
                if self.command == 'GET' and not release.wait(4):
                    return
                super().do_GET()
            except (BrokenPipeError, ConnectionResetError):
                # The proxy may have already closed its upstream socket.
                pass
            finally:
                if self.command == 'GET':
                    slow_done.set()

        do_POST = do_GET

    p.up.RequestHandlerClass = Upstream
    with p:
        try:
            token = p.issue()['token']
            started = time.monotonic()
            status, _ = p.api('GET', '/local/models', token=token)
            elapsed = time.monotonic() - started
            assert status == 504, status
            assert 0.2 <= elapsed < 3, elapsed
            assert attempts == [('GET', '/v1/models')], attempts

            body = {'model': 'tiny', 'messages': []}
            status, result = p.api('POST', '/local/chat/completions', body, token=token)
            assert status == 200, status
            assert result == {'echo': body}, result
            assert not slow_done.is_set(), 'slow upstream finished before recovery'
        finally:
            release.set()
        assert slow_done.wait(2), 'slow upstream did not finish'
        assert attempts == [('GET', '/v1/models'), ('POST', '/v1/chat/completions')], attempts


if __name__ == '__main__':
    main()

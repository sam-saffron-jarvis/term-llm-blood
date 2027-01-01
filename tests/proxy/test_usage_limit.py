"""Exercise the global Go limit across callers with real, gated loopback SSE transfers."""
import http.client
import json
import sys
from contextlib import ExitStack
from time import monotonic

from proxy_fixture import Proxy


def main(binary):
    stream_path = '/local/chat/completions'
    models_path = '/local/models'
    body = {'model': 'tiny', 'stream': True, 'messages': []}
    hello = b'data: hello\n\n'
    done = b'data: [DONE]\n\n'

    with Proxy(binary,flags=["--max-concurrent","4"]) as p, ExitStack() as stack:
        caller = p.issue(name='stream-caller')['token']
        other = p.issue(name='independent-caller')['token']
        headers = {'Authorization': 'Bearer ' + caller, 'Content-Type': 'application/json'}
        initial = len(p.seen)
        p.gate.clear()
        deadline = monotonic() + 4  # The fixture releases each stream after four seconds.
        streams = []
        try:
            for slot in range(4):
                conn = http.client.HTTPConnection('127.0.0.1', p.port, timeout=5)
                stack.callback(conn.close)
                conn.request('POST', stream_path, json.dumps(body), headers)
                response = conn.getresponse()
                stack.callback(response.close)
                assert response.status == 200, (slot + 1, response.status)
                assert response.getheader('Content-Type').split(';')[0] == 'text/event-stream'
                assert response.read(len(hello)) == hello
                streams.append(response)

            status, _ = p.api('POST', stream_path, body, token=caller)
            assert status == 503, status
            assert len(p.seen) == initial + 4, 'rejected transfer reached upstream'
            assert p.api('GET', models_path, token=other)[0] == 503
            assert monotonic() < deadline, 'fixture hold expired before isolation was verified'
        finally:
            p.gate.set()

        for response in streams:
            assert response.read() == done
        assert p.api('POST', stream_path, body, token=caller) == (200, (hello + done).decode())
        assert p.api('GET', models_path, token=other) == (200, {'data': [{'id': 'tiny'}]})
        assert len(p.seen) == initial + 6


if __name__ == '__main__':
    main(sys.argv[1])

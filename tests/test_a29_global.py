"""Four proxy shards must share a single three-request admission limit."""
from contextlib import ExitStack, closing
from http.client import HTTPConnection
import sys
import time

from proxy_fixture import Proxy


p = Proxy(sys.argv[1], flags=['--max-concurrent', '3'])
p.env['TERM_PROXY_SHARDS'] = '4'
first = b'data: hello\n\n'
done = b'data: [DONE]\n\n'


class GatedUpstream(p.up.RequestHandlerClass):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers['Content-Length']))
        p.seen.append((self.command, self.path, {}, raw))
        if self.headers.get('Authorization') != 'Bearer ' + p.key:
            return self.send_error(401)
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()
        self.wfile.write(first)
        self.wfile.flush()
        # Only the test, not a fixture timeout, can release these streams.
        p.gate.wait()
        try:
            self.wfile.write(done)
        except (BrokenPipeError, ConnectionResetError):
            pass


p.up.RequestHandlerClass = GatedUpstream
with p, ExitStack() as cleanup:
    holders = [p.issue(f'holder-{i}')['token'] for i in range(3)]
    probe = p.issue('probe')['token']
    p.gate.clear()
    replies = []
    try:
        for token in holders:
            client = cleanup.enter_context(closing(HTTPConnection('127.0.0.1', p.port, timeout=5)))
            client.request('POST', '/local/chat/completions', '{"model":"tiny","stream":true}',
                           {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
            reply = cleanup.enter_context(closing(client.getresponse()))
            assert reply.status == 200, reply.status
            assert reply.read(len(first)) == first
            replies.append(reply)

        for i in range(12):  # api() opens a fresh TCP connection each time.
            status, _ = p.api('GET', '/local/models', token=probe)
            assert status == 503, (i, status)
        assert len(p.seen) == 3, 'a rejected request reached upstream'
    finally:
        p.gate.set()

    for reply in replies:
        assert reply.read() == done
    deadline = time.monotonic() + 8
    while True:
        status, body = p.api('GET', '/local/models', token=probe)
        if status != 503:
            assert (status, body) == (200, {'data': [{'id': 'tiny'}]}), status
            break
        assert time.monotonic() < deadline, 'no capacity returned after streams ended'
        time.sleep(.025)
    assert len(p.seen) == 4, 'unexpected upstream request or replay'

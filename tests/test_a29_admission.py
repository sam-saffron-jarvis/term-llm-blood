"""Exercise the shared forward limit with four proxy shards on loopback."""
import http.client
import sys
import time
from contextlib import ExitStack

from proxy_fixture import Proxy


def main(binary):
    cap = 4
    p = Proxy(binary, flags=['--max-concurrent', str(cap)])
    p.env['TERM_PROXY_SHARDS'] = '4'
    p.gate.clear()
    first = b'data: hello\n\n'

    class HeldUpstream(p.up.RequestHandlerClass):
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            if self.headers.get('Authorization') != 'Bearer ' + p.key:
                return self.send_error(401)
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            self.wfile.write(first)
            self.wfile.flush()
            # Only teardown opens the gate; upstream completion cannot free a slot.
            p.gate.wait()

    p.up.RequestHandlerClass = HeldUpstream
    with p, ExitStack() as held:
        token = p.issue('streamer')['token']

        def stream():
            conn = http.client.HTTPConnection('127.0.0.1', p.port, timeout=5)
            held.callback(conn.close)
            conn.request('POST', '/local/chat/completions', '{"stream":true}',
                         {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
            response = held.enter_context(conn.getresponse())
            assert response.status == 200 and response.read(len(first)) == first
            return conn, response

        streams = [stream() for _ in range(cap)]
        assert p.api('GET', '/healthz', token='')[0] == 200
        probe_token = p.issue('probe')['token']  # Admin state and write while saturated.
        providers = p.discovery(probe_token)['providers']
        assert [(x['id'], [r['name'] for r in x['routes']]) for x in providers] == [('openai', ['local'])]

        def probe():
            return p.api('GET', '/local/models', token=probe_token)

        for _ in range(8):
            assert probe()[0] == 503

        conn, response = streams.pop()
        response.close()
        conn.close()
        deadline = time.monotonic() + 8
        result = probe()
        while result[0] == 503 and time.monotonic() < deadline:
            time.sleep(.025)
            result = probe()
        assert result == (200, {'data': [{'id': 'tiny'}]}), 'disconnect did not release a slot'


if __name__ == '__main__':
    main(sys.argv[1])

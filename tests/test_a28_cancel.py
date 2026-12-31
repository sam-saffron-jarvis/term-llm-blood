"""A downstream SSE disconnect finalizes its admission and frees the only slot."""
import http.client
import json
import sqlite3
import sys
import time
from contextlib import closing

from proxy_fixture import Proxy


def main(binary):
    p = Proxy(binary, flags=['--max-concurrent', '1'])
    p.gate.clear()
    first = b'data: hello\n\n'
    stream = '/local/chat/completions'

    class GatedUpstream(p.up.RequestHandlerClass):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers['Content-Length']))
            p.seen.append((self.command, self.path, {}, raw))
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.end_headers()
            self.wfile.write(first)
            self.wfile.flush()
            p.gate.wait()
            try:
                self.wfile.write(b'data: [DONE]\n\n')
            except (BrokenPipeError, ConnectionResetError):
                pass

    p.up.RequestHandlerClass = GatedUpstream
    with p:
        token = p.issue()['token']
        wal = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'
        with closing(sqlite3.connect(wal, uri=True)) as db:
            with closing(http.client.HTTPConnection('127.0.0.1', p.port, timeout=5)) as c:
                c.request('POST', stream, '{"stream":true}',
                          {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
                with closing(c.getresponse()) as r:
                    assert r.status == 200 and r.read(len(first)) == first
                    (request_id, seq, outcome), = db.execute('select id,seq,outcome from requests')
                    assert outcome == 'unknown', outcome
                    assert p.api('GET', '/local/models', token=token)[0] == 503
            # Both response and connection are closed before upstream can finish.
            p.gate.set()
            deadline = time.monotonic() + 8
            while True:
                (finished_seq, outcome, record, money), = db.execute(
                    'select r.seq,r.outcome,r.data,m.data from requests r '
                    'join money_history m on r.id=m.request_id where r.id=?', (request_id,))
                assert finished_seq == seq
                if outcome in ('error', 'complete'):
                    assert json.loads(record)['money'] == json.loads(money)['Money']
                    status, body = p.api('GET', '/local/models', token=token)
                    if status != 503:
                        assert (status, body) == (200, {'data': [{'id': 'tiny'}]})
                        break
                assert time.monotonic() < deadline, 'missing terminal record or leaked slot'
                time.sleep(.025)
            assert [(method, path) for method, path, _, _ in p.seen] == [
                ('POST', '/v1/chat/completions'), ('GET', '/v1/models')]
    print('OK: disconnected SSE finalized once and returned capacity without upstream replay')


if __name__ == '__main__':
    main(sys.argv[1])

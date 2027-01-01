"""Ten distinct native callers overlap on fresh TCP connections."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
import sys
from threading import Barrier

from proxy_fixture import Proxy


def check_overlap(binary):
    count = 10
    p = Proxy(binary)
    p.env['TERM_PROXY_NATIVE'] = '1'
    arrived = Barrier(count, timeout=4)

    class Upstream(p.up.RequestHandlerClass):
        def do_POST(self):
            if self.path != '/v1/chat/completions' or self.headers.get('Authorization') != 'Bearer ' + p.key:
                return self.send_error(400)
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            # No request can get a successful response until all ten are upstream.
            arrived.wait()
            response = json.dumps({'echo': body}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    p.up.RequestHandlerClass = Upstream
    with p:
        bodies = {f'overlap-{i}': {'model': 'tiny', 'marker': i, 'padding': 'x' * i}
                  for i in range(count)}
        issued = {name: p.issue(name) for name in bodies}
        assert len({caller['token'] for caller in issued.values()}) == count
        assert len({caller['caller']['id'] for caller in issued.values()}) == count

        def request(name):
            # api() opens and closes a separate HTTPConnection for each caller.
            status, response = p.api('POST', '/local/chat/completions', bodies[name], token=issued[name]['token'])
            assert status == 200, (name, status)
            assert response == {'echo': bodies[name]}, name

        with ThreadPoolExecutor(max_workers=count) as pool:
            list(pool.map(request, bodies))

        uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True)) as db:
            rows = db.execute('''SELECT r.id, r.seq, r.outcome, r.data, m.data
                                 FROM requests r LEFT JOIN money_history m ON m.request_id = r.id''').fetchall()
            assert len(rows) == db.execute('SELECT count(*) FROM money_history').fetchone()[0] == count
        assert len({row[0] for row in rows}) == len({row[1] for row in rows}) == count
        seen = set()
        for request_id, _, outcome, record, money in rows:
            assert money is not None, request_id
            meta, entry = json.loads(record), json.loads(money)
            name = meta['caller_name']
            assert name in bodies and name not in seen, name
            seen.add(name)
            assert meta['id'] == request_id and meta['caller_id'] == entry['DeviceID'] == issued[name]['caller']['id']
            assert outcome == meta['outcome'] == 'complete' and meta['status'] == 200, name
            assert meta['sent'] == len(json.dumps(bodies[name]).encode()) and meta['money'] == entry['Money'], name
        assert seen == bodies.keys()


if __name__ == '__main__':
    check_overlap(sys.argv[1])

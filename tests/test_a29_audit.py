"""Concurrent upstream arrivals must see their own committed audit pair."""
import json
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.server import BaseHTTPRequestHandler
from queue import SimpleQueue
from threading import Barrier

from proxy_fixture import Proxy


def check(binary):
    probes = [f'audit-{i}' for i in range(8)]
    p = Proxy(binary, flags=('--max-concurrent', str(len(probes))))
    p.env['TERM_PROXY_SHARDS'] = '4'
    db_uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'
    arrivals, hold = SimpleQueue(), Barrier(len(probes), timeout=5)
    callers = {}
    query = ('SELECT r.caller,r.id,r.seq,r.outcome FROM requests r '
             'JOIN money_history m ON m.request_id=r.id')

    class Up(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            try:
                assert self.path == '/v1/chat/completions', self.path
                assert self.headers.get('Authorization') == 'Bearer ' + p.key
                obj = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                caller = callers[obj['messages'][0]['content']]['caller']['id']
                with closing(sqlite3.connect(db_uri, uri=True)) as db:
                    rows = db.execute(query + ' WHERE r.caller=?', (caller,)).fetchall()
                assert len(rows) == 1, ('missing or duplicate admission pair', caller, rows)
                _, request_id, seq, outcome = rows[0]
                assert request_id and seq > 0 and outcome == 'unknown', rows
                arrivals.put((caller, request_id, seq))
                # No upstream response can finish before all arrivals have checked SQLite.
                hold.wait()
            except Exception:
                hold.abort()
                raise
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

    p.up.RequestHandlerClass = Up
    with p, ThreadPoolExecutor(max_workers=len(probes)) as pool:
        callers.update((probe, p.issue(probe)) for probe in probes)

        def call(probe):
            body = {'model': 'tiny', 'messages': [{'role': 'user', 'content': probe}]}
            status, response = p.api('POST', '/local/chat/completions', body,
                                     token=callers[probe]['token'])
            assert status == 200 and response == {'ok': True}, (probe, status)

        list(pool.map(call, probes))
        admitted = {arrivals.get_nowait() for _ in probes}
        assert len(admitted) == len(probes) and arrivals.empty()
        with closing(sqlite3.connect(db_uri, uri=True)) as db:
            assert db.execute('SELECT count(*) FROM requests').fetchone() == (len(probes),)
            assert db.execute('SELECT count(*) FROM money_history').fetchone() == (len(probes),)
            assert set(db.execute(query)) == {(*row, 'complete') for row in admitted}


check(sys.argv[1])
print('OK: concurrent four-shard proxy admissions were visible at upstream arrival')

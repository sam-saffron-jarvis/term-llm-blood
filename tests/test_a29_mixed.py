"""Four-shard proxy keeps concurrent SSE and JSON ledger metadata distinct."""
import http.client, json, sqlite3, sys, threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from proxy_fixture import Proxy

p = Proxy(sys.argv[1], meter=True)
p.env['TERM_PROXY_SHARDS'] = '4'
release, short_ready = threading.Event(), threading.Barrier(4, timeout=10)
path = '/local/chat/completions'
usage = {f'mixed-{i}': (i + 11, 2 * i + 3) for i in range(8)}
streaming = set(list(usage)[:4])
def reply(name):
    i, o = usage[name]
    return {'model': name, 'choices': [], 'object': 'chat.completion.chunk' if name in streaming else 'chat.completion',
            'usage': {'prompt_tokens': i, 'completion_tokens': o, 'total_tokens': i + o}}
def ending(name):
    return b'data: ' + json.dumps(reply(name)).encode() + b'\n\ndata: [DONE]\n\n'

class Upstream(p.up.RequestHandlerClass):
    def do_POST(self):
        if self.headers.get('Authorization') != 'Bearer ' + p.key or self.path != '/v1/chat/completions':
            return self.send_error(400)
        name = json.loads(self.rfile.read(int(self.headers['Content-Length'])))['model']
        p.seen.append(name)
        sse = name in streaming
        if not sse:
            short_ready.wait()
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream' if sse else 'application/json')
        self.end_headers()
        if sse:
            self.wfile.write(b': ready\n\n'); self.wfile.flush()
            release.wait(); self.wfile.write(ending(name))
        else:
            self.wfile.write(json.dumps(reply(name)).encode())
p.up.RequestHandlerClass = Upstream
with p, ExitStack() as stack:
    callers = {name: p.issue(name) for name in usage}
    uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'
    def snapshot(pending):
        with closing(sqlite3.connect(uri, uri=True)) as db:
            rows = db.execute('SELECT r.id,r.seq,r.outcome,r.data,m.data FROM requests r LEFT JOIN money_history m ON m.request_id=r.id').fetchall()
            assert len(rows) == db.execute('SELECT count(*) FROM money_history').fetchone()[0] == len(usage)
        assert len({r[0] for r in rows}) == len({r[1] for r in rows}) == len(usage)
        pairs = {}
        for rid, seq, outcome, record, money in rows:
            meta, entry = json.loads(record), json.loads(money)
            name = meta['caller_name']; i, o = usage[name]
            assert meta['id'] == rid and meta['caller_id'] == entry['DeviceID'] == callers[name]['caller']['id']
            assert meta['money'] == entry['Money'] and outcome == meta['outcome'] == ('unknown' if name in pending else 'complete')
            if name not in pending:
                assert meta['status'] == 200 and meta['usage'] == entry['usage'] == {'usage': {'input': i, 'output': o, 'total': i + o}}
            pairs[name] = (rid, seq)
        assert pairs.keys() == usage.keys()
        return pairs
    def short(name):
        assert p.api('POST', path, {'model': name}, token=callers[name]['token']) == (200, reply(name))
    streams = {}
    try:
        for name in sorted(streaming):
            c = stack.enter_context(closing(http.client.HTTPConnection('127.0.0.1', p.port, timeout=15)))
            c.request('POST', path, json.dumps({'model': name, 'stream': True}), {'Authorization': 'Bearer ' + callers[name]['token'], 'Content-Type': 'application/json'})
            r = streams[name] = stack.enter_context(closing(c.getresponse())); assert r.status == 200 and r.read(9) == b': ready\n\n'
        with ThreadPoolExecutor(4) as pool: list(pool.map(short, sorted(usage.keys() - streaming)))
        pairs = snapshot(streaming)
    finally: release.set()
    assert all(r.read() == ending(name) for name, r in streams.items())
    assert snapshot(set()) == pairs and Counter(p.seen) == Counter(usage.keys())

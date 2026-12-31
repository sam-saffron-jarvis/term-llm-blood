"""Concurrent Chat and Responses SSE keep their usage and ledger pairs separate."""
import json, sqlite3, sys, threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
from proxy_fixture import Proxy

def frame(data):
    return b'data: ' + json.dumps(data).encode() + b'\n\n'

chat, responses = '/chat/completions', '/responses'
counts = {chat: (17, 5, 22), responses: (23, 11, 34)}
starts = {path: f': synthetic {path}\n\n'.encode() for path in counts}
ends = {
    chat: frame({'object': 'chat.completion.chunk', 'model': 'tiny', 'choices': [],
                 'usage': dict(zip(('prompt_tokens', 'completion_tokens', 'total_tokens'), counts[chat]))})
    + b'data: [DONE]\n\n',
    responses: b'event: response.completed\n' + frame({'type': 'response.completed', 'response': {
        'model': 'tiny', 'usage': dict(zip(('input_tokens', 'output_tokens', 'total_tokens'), counts[responses]))}}),
}
p = Proxy(sys.argv[1], meter=True)
p.cfg.write_text(p.cfg.read_text().replace('"POST =/chat/completions"', '"POST =/chat/completions", "POST =/responses"'))
ready, release = threading.Barrier(3, timeout=10), threading.Event()

class Up(p.up.RequestHandlerClass):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        path = self.path.removeprefix('/v1')
        if path not in starts or not body.get('stream') or self.headers.get('Authorization') != 'Bearer ' + p.key:
            return self.send_error(400)
        self.send_response(200); self.send_header('Content-Type', 'text/event-stream'); self.end_headers()
        self.wfile.write(starts[path]); self.wfile.flush()
        if release.wait(15):
            self.wfile.write(ends[path])

p.up.RequestHandlerClass = Up
with p, ThreadPoolExecutor(2) as pool:
    names = {chat: 'chat-sse', responses: 'responses-sse'}
    tokens = {path: p.issue(name)['token'] for path, name in names.items()}
    uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'

    def pair(path, outcome):
        with closing(sqlite3.connect(uri, uri=True)) as db:
            (seq, state, record, money), = db.execute('SELECT r.seq,r.outcome,r.data,m.data FROM requests r '
                'LEFT JOIN money_history m ON r.id=m.request_id AND r.caller=m.caller WHERE r.path LIKE ?', ('%' + path,))
        meta, entry = json.loads(record), json.loads(money)
        assert state == meta['outcome'] == outcome and meta['caller_name'] == names[path]
        assert meta['money'] == entry['Money'] and meta['caller_id'] == entry['DeviceID']
        assert meta['money']['kind'] == ('unmeasured' if outcome == 'unknown' else 'unspecified')
        if outcome == 'complete':
            assert tuple(meta['usage']['usage'][k] for k in ('input', 'output', 'total')) == counts[path]
        return seq, meta['id']

    def stream(path):
        chat_input = {'messages': [{'role': 'user', 'content': 'test'}], 'stream_options': {'include_usage': True}}
        body = {'model': 'tiny', 'stream': True, **(chat_input if path == chat else {'input': 'test'})}
        with closing(HTTPConnection('127.0.0.1', p.port, timeout=15)) as c:
            c.request('POST', '/local' + path, json.dumps(body), {'Authorization': 'Bearer ' + tokens[path], 'Content-Type': 'application/json'})
            r = c.getresponse(); assert r.status == 200 and r.read(len(starts[path])) == starts[path]
            ready.wait(); assert r.read() == ends[path]
            return pair(path, 'complete')

    calls = {path: pool.submit(stream, path) for path in counts}
    try:
        ready.wait(); pending = {path: pair(path, 'unknown') for path in counts}
    finally:
        release.set()
    assert {path: job.result() for path, job in calls.items()} == pending and len(set(pending.values())) == 2
    with closing(sqlite3.connect(uri, uri=True)) as db:
        assert db.execute('SELECT (SELECT count(*) FROM requests), (SELECT count(*) FROM money_history)').fetchone() == (2, 2)
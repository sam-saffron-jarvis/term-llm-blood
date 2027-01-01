"""SIGTERM stops accepting connections but drains overlapping SSE requests durably."""
import http.client, json, socket, sqlite3, sys, threading, time
from contextlib import ExitStack, closing
from proxy_fixture import Proxy


class HeldGate(threading.Event):
    def wait(self, timeout=None):
        # Release explicitly, rather than letting the fixture's timer finish a stream.
        return super().wait()


count = 4
p = Proxy(sys.argv[1])
p.gate = HeldGate()  # Proxy.__exit__ also releases this on failure.
p.cfg.write_text(p.cfg.read_text().replace('    enabled: true', '    billing: local\n    enabled: true'))
uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'


def pairs(outcome, kind):
    with closing(sqlite3.connect(uri, uri=True)) as db:
        assert db.execute('pragma journal_mode').fetchone() == ('wal',)
        rows = db.execute('select r.id,r.seq,r.outcome,r.data,m.data from requests r '
                          'left join money_history m on r.id=m.request_id').fetchall()
        assert len(rows) == count
        assert db.execute('select count(*) from money_history').fetchone() == (count,)
        ids = set()
        for rid, seq, actual, record, money in rows:
            assert actual == outcome, (rid, actual, outcome)
            assert money is not None, rid
            meta, entry = json.loads(record), json.loads(money)
            assert meta['money'] == entry['Money'] and meta['caller_id'] == entry['DeviceID']
            assert meta['money']['kind'] == kind
            ids.add((rid, seq))
        return ids


with p, ExitStack() as stack:
    token = p.issue()['token']
    streams = []
    for _ in range(count):
        c = stack.enter_context(closing(http.client.HTTPConnection('127.0.0.1', p.port, timeout=8)))
        c.request('POST', '/local/chat/completions', '{"stream":true}',
                  {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
        r = stack.enter_context(closing(c.getresponse()))
        assert r.status == 200 and r.readline() == b'data: hello\n'
        streams.append(r)

    p.proc.terminate()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(('127.0.0.1', p.port), timeout=1):
                pass
        except (ConnectionRefusedError, ConnectionResetError):
            break
        time.sleep(.02)
    else:
        raise AssertionError('listener still accepting after SIGTERM')
    assert p.proc.poll() is None, 'proxy exited with streams still open'
    admitted = pairs('unknown', 'unmeasured')
    p.gate.set()
    for r in streams:
        assert r.read() == b'\ndata: [DONE]\n\n'
    assert pairs('complete', 'none') == admitted
    assert p.proc.wait(timeout=8) == 0
    assert pairs('complete', 'none') == admitted
    assert len(p.seen) == count, 'unexpected upstream replay'
print('OK: SIGTERM drained all streams and persisted their terminal pairs')

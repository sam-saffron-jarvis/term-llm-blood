"""An until-close SSE response streams before its ledger timing is finalized."""
import http.client
import json
import sqlite3
import sys
import time
from contextlib import closing

from proxy_fixture import Proxy


def check(binary):
    p = Proxy(binary)
    p.env['TERM_PROXY_NATIVE'] = '1'
    with p:
        issued = p.issue(name='paced-sse')
        caller = issued['caller']['id']
        database = p.root / 'state/blood-proxy.sqlite3'
        with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as db:
            def rows():
                return db.execute(
                    'SELECT seq,id,outcome,data FROM requests WHERE caller=?', (caller,),
                ).fetchall()

            conn = http.client.HTTPConnection('127.0.0.1', p.port, timeout=5)
            first = b'data: hello\n\n'
            p.gate.clear()
            # The fixture's four-second fallback cannot run before this deadline.
            gate_deadline = time.monotonic() + 4
            try:
                conn.request('POST', '/local/chat/completions', '{"stream":true}', {
                    'Authorization': 'Bearer ' + issued['token'],
                    'Content-Type': 'application/json',
                })
                with conn.getresponse() as response:
                    assert response.status == 200, response.status
                    assert response.headers.get_content_type() == 'text/event-stream'
                    assert response.read(len(first)) == first
                    assert time.monotonic() < gate_deadline, 'first event was buffered'
                    [(seq, request_id, outcome, data)] = rows()
                    assert request_id and outcome == json.loads(data)['outcome'] == 'unknown'
                    assert time.monotonic() < gate_deadline, 'gate expired before ledger check'
                    p.gate.set()
                    assert response.read() == b'data: [DONE]\n\n'
            finally:
                p.gate.set()
                conn.close()

            # EOF can reach the client before the asynchronous writer commits.
            deadline = time.monotonic() + 3
            while True:
                [(final_seq, final_id, outcome, data)] = rows()
                assert (final_seq, final_id) == (seq, request_id)
                if outcome == 'complete':
                    break
                assert outcome == 'unknown' and time.monotonic() < deadline, outcome
                time.sleep(0.02)
            record = json.loads(data)
            assert (record['outcome'], record['status']) == ('complete', 200)
            first_ms, total_ms = record['first_byte_ms'], record['total_ms']
            assert type(first_ms) is type(total_ms) is int
            assert 0 <= first_ms <= total_ms, (first_ms, total_ms)


if __name__ == '__main__':
    check(sys.argv[1])

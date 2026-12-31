"""Native sized JSON responses persist paired token counts, not HTTP bodies."""
from contextlib import closing
from http.client import HTTPConnection
import json
import sqlite3
import sys
import time

from proxy_fixture import Proxy


def check(binary):
    p = Proxy(binary, meter=True)
    p.env['TERM_PROXY_NATIVE'] = '1'
    prompt, answer = 'a30-sized-private-prompt', 'a30-sized-private-answer'
    payload = {'model': 'tiny', 'messages': [{'role': 'user', 'content': prompt}]}
    reply = json.dumps({
        'object': 'chat.completion', 'model': 'tiny',
        'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': answer}}],
        'usage': {'prompt_tokens': 17, 'completion_tokens': 5, 'total_tokens': 22},
    }).encode()

    class Upstream(p.up.RequestHandlerClass):
        protocol_version = 'HTTP/1.1'

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get('Content-Length', '0')))
            if (self.path != '/v1/chat/completions' or json.loads(body or b'{}') != payload
                    or self.headers.get('Authorization') != 'Bearer ' + p.key):
                return self.send_error(400)
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

    p.up.RequestHandlerClass = Upstream
    with p:
        caller = p.issue('sized')
        with closing(HTTPConnection('127.0.0.1', p.port, timeout=5)) as conn:
            conn.request('POST', '/local/chat/completions', json.dumps(payload), {
                'Authorization': 'Bearer ' + caller['token'], 'Content-Type': 'application/json',
            })
            response = conn.getresponse()
            assert response.status == 200, response.status
            assert response.headers.get_content_type() == 'application/json'
            assert response.read() == reply, 'proxy changed the response body'

        uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True)) as db:
            for _ in range(100):
                rows = db.execute('SELECT r.outcome, r.data, m.data FROM requests r '
                                  'JOIN money_history m ON m.request_id = r.id').fetchall()
                if len(rows) == 1 and rows[0][0] == 'complete':
                    break
                time.sleep(0.02)
            assert db.execute('SELECT (SELECT count(*) FROM requests), '
                              '(SELECT count(*) FROM money_history)').fetchone() == (1, 1)
        (outcome, raw_request, raw_money), = rows
        assert outcome == 'complete', outcome
        assert all(marker not in raw for marker in (prompt, answer) for raw in (raw_request, raw_money))
        record, entry = json.loads(raw_request), json.loads(raw_money)
        assert record['status'] == 200 and record['caller_id'] == entry['DeviceID'] == caller['caller']['id']
        for data in (record, entry):
            counts = data['usage']['usage']
            for key, expected in {'input': 17, 'output': 5, 'total': 22}.items():
                assert type(counts[key]) is int and counts[key] == expected, key

if __name__ == '__main__':
    check(sys.argv[1])

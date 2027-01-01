"""Sequential replies on one connection expose ordered terminal pairs in WAL."""
import http.client
import json
import sqlite3
import sys
from contextlib import closing

from proxy_fixture import Proxy


def check_ordering(binary):
    proxy = Proxy(binary)
    proxy.cfg.write_text(proxy.cfg.read_text().replace(
        '    enabled: true', '    billing: local\n    enabled: true'))
    with proxy:
        token = proxy.issue('ordering')['token']
        headers = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
        uri = (proxy.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as db, closing(
            http.client.HTTPConnection('127.0.0.1', proxy.port, timeout=5)
        ) as client:
            client.connect()
            sock = client.sock
            previous = []
            for i in range(12):
                # Distinct sent lengths identify each request in the ordered rows.
                payload = {'padding': 'x' * (2 * i), 'stream': bool(i % 2)}
                body = json.dumps(payload).encode()
                client.request('POST', '/local/chat/completions', body, headers)
                response = client.getresponse()
                result = response.read()
                rows = db.execute('''
                    SELECT r.seq, r.id, r.outcome, r.data, m.data
                    FROM requests r LEFT JOIN money_history m ON r.id = m.request_id
                    ORDER BY r.seq
                ''').fetchall()

                assert response.status == 200, response.status
                assert client.sock is sock and not response.will_close, 'lost keepalive'
                if payload['stream']:
                    assert result.endswith(b'data: [DONE]\n\n')
                else:
                    assert json.loads(result) == {'echo': payload}
                assert len(rows) == i + 1, (i, len(rows))
                seq, request_id, outcome, record, money = rows[-1]
                assert outcome == 'complete' and money is not None, (i, seq, outcome)
                meta, entry = json.loads(record), json.loads(money)
                assert meta['sent'] == len(body), (i, seq, meta['sent'])
                assert meta['outcome'] == 'complete' and meta['caller_name'] == 'ordering'
                assert entry['DeviceID'] == meta['caller_id']
                assert entry['Money'] == meta['money'] == {'billing': 'local', 'kind': 'none'}
                assert not previous or seq > previous[-1][0], (previous, seq)
                assert all(request_id != old_id for _, old_id in previous)
                previous.append((seq, request_id))
                assert [(row[0], row[1]) for row in rows] == previous


if __name__ == '__main__':
    check_ordering(sys.argv[1])
    print('OK: sequential keepalive replies expose strictly ordered terminal WAL pairs')

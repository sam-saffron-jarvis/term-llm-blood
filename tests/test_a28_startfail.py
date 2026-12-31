"""An admission INSERT failure does not forward or leave an audit pair."""
import json
import sqlite3
import sys
from contextlib import closing

from proxy_fixture import Proxy


with Proxy(sys.argv[1]) as p:
    token = p.issue()['token']
    endpoint = '/local/chat/completions'
    uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=rw'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        counts = 'SELECT (SELECT count(*) FROM requests), (SELECT count(*) FROM money_history)'
        assert db.execute(counts).fetchone() == (0, 0)
        db.execute('''CREATE TRIGGER fail_admission BEFORE INSERT ON requests
                      BEGIN SELECT RAISE(ABORT, 'synthetic admission failure'); END''')
        db.commit()

        status, _ = p.api('POST', endpoint, {'model': 'blocked'}, token=token)
        assert status == 503, status
        assert len(p.seen) == 0, len(p.seen)
        assert db.execute(counts).fetchone() == (0, 0)

        db.execute('DROP TRIGGER fail_admission')
        db.commit()
        body = {'model': 'recovered'}
        status, response = p.api('POST', endpoint, body, token=token)
        assert status == 200, status
        assert response == {'echo': body}
        assert len(p.seen) == 1, len(p.seen)
        method, path, _, raw = p.seen[0]
        assert (method, path, json.loads(raw)) == ('POST', '/v1/chat/completions', body)
        assert db.execute(counts).fetchone() == (1, 1)
        assert db.execute('''SELECT r.outcome FROM requests r
                             JOIN money_history m ON m.request_id = r.id''').fetchall() == [('complete',)]

print('OK: failed admission did not forward or persist; removing the trigger restored service')

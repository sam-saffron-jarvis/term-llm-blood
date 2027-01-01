"""A failed native admission rolls back both audit rows and never reaches upstream."""
import sqlite3
import sys
from contextlib import closing

from proxy_fixture import Proxy

p = Proxy(sys.argv[1])
p.env['TERM_PROXY_NATIVE'] = '1'
with p:
    token = p.issue()['token']
    path = '/local/chat/completions'
    payload = {'model': 'tiny', 'messages': [{'role': 'user', 'content': 'hello'}]}
    uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=rw'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        def counts():
            return tuple(db.execute(f'SELECT count(*) FROM {table}').fetchone()[0]
                         for table in ('requests', 'money_history'))

        assert counts() == (0, 0), 'unexpected audit rows before test'
        # Fail the second write after the request row has been inserted. ABORT
        # undoes the money statement, but the writer must roll back the request.
        with db:
            db.execute('''
                CREATE TRIGGER fail_admission AFTER INSERT ON money_history
                BEGIN
                    SELECT RAISE(ABORT, 'synthetic admission failure');
                END
            ''')
        try:
            status, _ = p.api('POST', path, payload, token=token)
            assert 500 <= status < 600, status
            assert not p.seen, 'failed admission reached upstream'
            assert counts() == (0, 0), 'failed admission left audit rows'
        finally:
            with db:
                db.execute('DROP TRIGGER fail_admission')

        status, body = p.api('POST', path, payload, token=token)
        assert status == 200, status
        assert body == {'echo': payload}, 'recovered POST did not return upstream response'
        assert [(method, target) for method, target, _, _ in p.seen] == [
            ('POST', '/v1/chat/completions'),
        ], 'expected exactly one upstream POST after recovery'
        assert counts() == (1, 1), 'recovered request did not persist one audit pair'
        assert db.execute('''
            SELECT count(*) FROM requests r JOIN money_history m ON m.request_id = r.id
        ''').fetchone() == (1,), 'recovered audit rows do not match'

print('OK: native admission abort rolled back both tables and recovered')

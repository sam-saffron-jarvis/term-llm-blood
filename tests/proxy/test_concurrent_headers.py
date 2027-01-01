"""The upstream handler sees the committed admission before sending headers."""
import json
import sqlite3
import sys
from concurrent.futures import Future
from contextlib import closing

from proxy_fixture import Proxy


p = Proxy(sys.argv[1])
admission = Future()
db_uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'


class Upstream(p.up.RequestHandlerClass):
    def do_POST(self):
        try:
            with closing(sqlite3.connect(db_uri, uri=True)) as db:
                row, = db.execute('''
                    SELECT r.outcome, r.data, m.data
                    FROM requests r JOIN money_history m ON r.id = m.request_id
                ''').fetchall()
                outcome, record, money = row
                meta, entry = json.loads(record), json.loads(money)
                assert outcome == 'unknown', outcome
                assert meta['money']['kind'] == 'unmeasured'
                assert meta['money'] == entry['Money']
                assert meta['caller_id'] == entry['DeviceID']
        except Exception as exc:
            admission.set_exception(exc)
        else:
            admission.set_result(None)
        super().do_POST()


p.up.RequestHandlerClass = Upstream
with p:
    token = p.issue()['token']
    body = {'model': 'tiny'}
    status, reply = p.api('POST', '/local/chat/completions', body, token=token)
    admission.result(timeout=0)
    assert status == 200, status
    assert reply == {'echo': body}
print('OK: upstream sees the committed unknown admission and money pair before replying')

"""Native proxy forwards one JSON POST and commits its terminal pair before EOF."""
import json
import sqlite3
import sys
from contextlib import closing

from proxy_fixture import Proxy


def check(binary):
    p = Proxy(binary)
    p.env['TERM_PROXY_NATIVE'] = '1'
    with p:
        issued = p.issue('short-caller')
        caller, token = issued['caller']['id'], issued['token']
        payload = {'model': 'tiny', 'messages': [{'role': 'user', 'content': 'echo me'}]}
        status, reply = p.api('POST', '/local/chat/completions', payload, token=token)
        assert status == 200, status
        assert reply == {'echo': payload}, 'caller did not receive upstream JSON echo'

        # Inspect the live store immediately after consuming the response; no retry or shutdown.
        uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True)) as db:
            requests = db.execute('SELECT id, caller, route, method, path, outcome, data '
                                  'FROM requests').fetchall()
            money = db.execute('SELECT request_id, data FROM money_history').fetchall()
        assert len(requests) == len(money) == 1, (len(requests), len(money))
        request_id, actual_caller, route, method, path, outcome, data = requests[0]
        assert (actual_caller, route, method, path.lstrip('/'), outcome) == (
            caller, 'local', 'POST', 'chat/completions', 'complete',
        )
        assert request_id and money[0][0] == request_id, 'terminal rows are not paired'
        record, entry = json.loads(data), json.loads(money[0][1])
        assert (record['status'], record['outcome']) == (200, 'complete')
        assert entry['DeviceID'] == caller and entry['Money'] == record['money']

        assert len(p.seen) == 1, len(p.seen)
        method, target, headers, raw = p.seen[0]
        assert (method, target) == ('POST', '/v1/chat/completions')
        auth = [value for name, value in headers.items() if name.lower() == 'authorization']
        assert auth == ['Bearer ' + p.key], 'upstream did not receive only the injected bearer'
        assert all(token not in value for value in headers.values()), 'caller token leaked upstream'
        assert json.loads(raw) == payload, 'upstream did not receive the caller JSON'


if __name__ == '__main__':
    check(sys.argv[1])
    print('OK: native POST echoed through the mounted route with one committed terminal pair')

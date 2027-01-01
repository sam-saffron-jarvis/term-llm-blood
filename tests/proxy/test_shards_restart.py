"""Changing shard counts on restart preserves caller grants and paired audit rows."""
import json
import sqlite3
import sys
from contextlib import closing

from proxy_fixture import Proxy


def pairs(uri):
    with closing(sqlite3.connect(uri, uri=True)) as db:
        rows = db.execute('''
            SELECT r.id, r.outcome, r.data, m.data
            FROM requests r LEFT JOIN money_history m ON m.request_id = r.id
            ORDER BY r.seq
        ''').fetchall()
        assert db.execute('SELECT count(*) FROM money_history').fetchone() == (len(rows),)
    result = []
    for request_id, outcome, request, money in rows:
        assert outcome == 'complete' and money is not None, (request_id, outcome)
        record, entry = json.loads(request), json.loads(money)
        assert record['caller_id'] == entry['DeviceID']
        assert record['money'] == entry['Money']
        result.append((request_id, record['caller_id']))
    return result


def check(binary):
    p = Proxy(binary)
    p.env['TERM_PROXY_SHARDS'] = '1'
    catalog, marker, route = p.cfg.read_text().partition('\nroutes:\n')
    assert marker
    catalog = catalog.replace('providers:\n', 'providers:\n  alternate: {label: Alternate}\n')
    alternate = route.replace('- name: local', '- name: alternate', 1).replace(
        'provider: openai', 'provider: alternate', 1).replace('/local/', '/alternate/', 1)
    p.cfg.write_text(catalog + marker + route + alternate)
    uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'
    expected = []
    grants = [('openai', 'local'), ('alternate', 'alternate')]
    with p:
        callers = [p.issue(route_name, [provider]) for provider, route_name in grants]
        for run, shards in enumerate((1, 4, 8, 2, 1)):
            if run:
                p.env['TERM_PROXY_SHARDS'] = str(shards)
                p.start()
            assert pairs(uri) == expected, shards
            state = {row['id']: row for row in p.state()['callers']}
            for caller, (provider, route_name) in zip(callers, grants):
                caller_id, token = caller['caller']['id'], caller['token']
                assert state[caller_id]['grants'] == [route_name], shards
                providers = p.discovery(token)['providers']
                assert [item['id'] for item in providers] == [provider], shards
                status, body = p.api('GET', f'/{route_name}/models', token=token)
                assert (status, body) == (200, {'data': [{'id': 'tiny'}]}), (shards, status)
            proc = p.proc
            p.stop()
            assert proc.returncode == 0, (shards, proc.returncode)
            rows = pairs(uri)
            assert rows[:len(expected)] == expected, shards
            assert [caller_id for _, caller_id in rows[len(expected):]] == [
                caller['caller']['id'] for caller in callers
            ], shards
            expected = rows
            assert len(p.seen) == len(expected), shards


if __name__ == '__main__':
    check(sys.argv[1])
    print('OK: grants and paired requests survived shard restarts 1 -> 4 -> 8 -> 2 -> 1')

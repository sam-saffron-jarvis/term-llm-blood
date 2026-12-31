"""Two two-shard proxy instances isolate callers, upstreams, and ledger rows."""
import json
import sqlite3
import sys
from contextlib import ExitStack, closing

from proxy_fixture import Proxy


def check(binary):
    with ExitStack() as stack:
        proxies = []
        for _ in range(2):
            proxy = Proxy(binary)
            proxy.env['TERM_PROXY_SHARDS'] = '2'
            proxies.append(stack.enter_context(proxy))
        assert proxies[0].root != proxies[1].root
        assert proxies[0].port != proxies[1].port
        names = ['isolated-left', 'isolated-right']
        callers = [p.issue(name) for p, name in zip(proxies, names)]
        ids = [caller['caller']['id'] for caller in callers]
        tokens = [caller['token'] for caller in callers]
        markers = [[], []]
        path = '/local/chat/completions'
        discovery = '/_proxy/client/v2/providers'

        for turn, side in enumerate((0, 1, 0, 1, 0)):
            p = proxies[side]
            marker = f'{names[side]}-{turn}'
            body = {'marker': marker}
            status, _ = p.api('POST', path, body, token=tokens[1 - side])
            assert status == 401, (side, 'foreign route', status)
            status, _ = p.api('GET', discovery, token=tokens[1 - side])
            assert status == 401, (side, 'foreign discovery', status)
            status, _ = p.api('GET', discovery, token=tokens[side])
            assert status == 200, (side, 'own discovery', status)
            assert p.api('POST', path, body, token=tokens[side]) == (200, {'echo': body})
            markers[side].append(marker)

        for side, p in enumerate(proxies):
            assert [json.loads(raw)['marker'] for _, _, _, raw in p.seen] == markers[side]
            assert [(c['id'], c['name']) for c in p.state()['callers']] == [(ids[side], names[side])]
            uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=ro'
            with closing(sqlite3.connect(uri, uri=True)) as db:
                for table in ('requests', 'money_history'):
                    assert db.execute(f'SELECT count(*) FROM {table}').fetchone() == (
                        len(markers[side]),
                    ), (side, table)
                rows = db.execute('SELECT r.outcome, r.data, m.data FROM requests r '
                                  'JOIN money_history m ON r.id=m.request_id').fetchall()
                assert len(rows) == len(markers[side]), side
                for outcome, request, money in rows:
                    assert outcome == 'complete', side
                    assert json.loads(request)['caller_id'] == ids[side], side
                    assert json.loads(money)['DeviceID'] == ids[side], side


if __name__ == '__main__':
    check(sys.argv[1])
    print('OK: two two-shard proxies isolate caller access, upstream traffic, and ledger rows')

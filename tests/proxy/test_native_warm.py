"""Native warm restart preserves route grants and the ledger without replay."""

from contextlib import closing
import json
import sqlite3
import sys

from proxy_fixture import Proxy


def snapshot(proxy):
    path = proxy.root / 'state' / 'blood-proxy.sqlite3'
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        with db:
            db.execute('BEGIN')
            grants = db.execute(
                'SELECT caller,route,authority FROM grants ORDER BY caller,route'
            ).fetchall()
            rows = db.execute(
                'SELECT seq,id,caller,route,method,path,outcome,data FROM requests ORDER BY seq'
            ).fetchall()
    return grants, rows


def check_request(row, caller):
    seq, request_id, owner, route, method, path, outcome, data = row
    assert seq > 0 and request_id
    assert (owner, route, method, path.lstrip('/'), outcome, json.loads(data)['status']) == (
        caller, 'local', 'POST', 'chat/completions', 'complete', 200,
    )


def check(binary):
    p = Proxy(binary)
    p.env['TERM_PROXY_NATIVE'] = '1'
    with p:
        issued = p.issue(name='warm-caller')
        caller, token = issued['caller']['id'], issued['token']
        path = '/local/chat/completions'
        before = {'model': 'tiny', 'messages': [{'role': 'user', 'content': 'before restart'}]}
        after = {'model': 'tiny', 'messages': [{'role': 'user', 'content': 'after restart'}]}

        def upstream():
            return [(method, target, json.loads(body)) for method, target, _, body in p.seen]

        first = ('POST', '/v1/chat/completions', before)
        second = ('POST', '/v1/chat/completions', after)
        assert p.api('POST', path, before, token=token) == (200, {'echo': before})
        assert upstream() == [first]
        p.stop()
        grants, original = snapshot(p)
        (owner, route, authority), = grants
        assert (owner, route) == (caller, 'local') and authority
        old, = original
        check_request(old, caller)

        p.start()
        assert snapshot(p) == (grants, original), 'warm startup changed grants or ledger'
        assert upstream() == [first], 'warm startup replayed a request upstream'
        assert p.api('POST', path, after, token=token) == (200, {'echo': after})
        p.stop()
        assert upstream() == [first, second], 'unexpected upstream request after warm restart'
        final_grants, (retained, new) = snapshot(p)
        assert final_grants == grants and retained == old
        check_request(new, caller)
        assert new[0] > old[0] and new[1] != old[1]


if __name__ == '__main__':
    check(sys.argv[1])

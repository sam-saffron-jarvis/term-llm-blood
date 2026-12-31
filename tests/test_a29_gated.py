"""A separate SQLite writer gates concurrent chats without blocking shard health."""
import http.client
import json
import select
import sqlite3
import sys
from collections import Counter
from contextlib import ExitStack, closing

from proxy_fixture import Proxy


COUNT = 8


def check(binary):
    p = Proxy(binary, flags=['--max-concurrent', str(COUNT)])
    p.env['TERM_PROXY_SHARDS'] = '4'
    with p, ExitStack() as stack:
        caller = p.issue('gated')
        headers = {'Authorization': 'Bearer ' + caller['token'], 'Content-Type': 'application/json'}
        texts = ['x' * (i + 1) for i in range(COUNT)]
        payloads = [{'model': 'tiny', 'messages': [{'role': 'user', 'content': text}]}
                    for text in texts]
        bodies = [json.dumps(payload).encode() for payload in payloads]
        uri = (p.root / 'state/blood-proxy.sqlite3').as_uri() + '?mode=rw'
        db = stack.enter_context(closing(sqlite3.connect(uri, uri=True)))
        chats = [stack.enter_context(closing(http.client.HTTPConnection(
            '127.0.0.1', p.port, timeout=10))) for _ in bodies]

        db.execute('BEGIN IMMEDIATE')
        try:
            for chat, body in zip(chats, bodies):
                chat.request('POST', '/local/chat/completions', body, headers)
            sockets = [chat.sock for chat in chats]
            # Observe the already-sent requests before probing health. Don't assume
            # how the listener assigns these connections to the four shards.
            assert not select.select(sockets, [], [], 0.25)[0], 'chat replied while locked'
            for _ in range(4):
                status, _ = p.api('GET', '/healthz', token='')
                assert status == 200, status
            assert not p.seen, 'upstream called before admission could commit'
            assert not select.select(sockets, [], [], 0)[0], 'chat replied while locked'
        finally:
            db.rollback()

        for chat, payload in zip(chats, payloads):
            with closing(chat.getresponse()) as reply:
                assert reply.status == 200, reply.status
                assert json.loads(reply.read()) == {'echo': payload}
        seen = Counter((method, path, json.loads(raw)['messages'][0]['content'])
                       for method, path, _, raw in p.seen)
        assert seen == Counter(('POST', '/v1/chat/completions', text) for text in texts)

        db.execute('BEGIN')
        rows = db.execute('SELECT id,caller,outcome,data FROM requests').fetchall()
        history = Counter(row[0] for row in db.execute('SELECT request_id FROM money_history'))
        ids = {row[0] for row in rows}
        assert len(rows) == len(ids) == COUNT
        assert history == Counter(ids)
        assert all(cid == caller['caller']['id'] and outcome == 'complete'
                   for _, cid, outcome, _ in rows)
        assert Counter(json.loads(raw)['sent'] for _, _, _, raw in rows) == Counter(map(len, bodies))


if __name__ == '__main__':
    check(sys.argv[1])
    print('OK: four-shard health stays responsive while SQLite gates eight chats; each completes once')

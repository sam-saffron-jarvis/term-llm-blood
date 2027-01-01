"""A four-shard proxy survives abandoned health requests without recording them."""
import socket
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

from proxy_fixture import Proxy


ROUNDS = 8
HEALTH = b'GET /healthz HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n'


def main():
    p = Proxy(sys.argv[1])
    p.env['TERM_PROXY_SHARDS'] = '4'
    with p:
        token = p.issue()['token']
        start_round = Barrier(2, timeout=10)

        def churn():
            for _ in range(ROUNDS):
                start_round.wait()
                for _ in range(2):
                    with socket.create_connection(('127.0.0.1', p.port), timeout=5) as sock:
                        sock.sendall(HEALTH)
                        # Close without consuming the response.

        def ordinary():
            status, body = p.api('GET', '/local/models', token=token)
            assert status == 200, status
            assert body == {'data': [{'id': 'tiny'}]}

        with ThreadPoolExecutor(max_workers=1) as pool:
            client = pool.submit(churn)
            try:
                for _ in range(ROUNDS):
                    start_round.wait()
                    ordinary()
                client.result()
            finally:
                start_round.abort()

        assert p.api('GET', '/healthz', token='')[0] == 200
        ordinary()
        p.stop()

        path = p.root / 'state' / 'blood-proxy.sqlite3'
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
            rows = db.execute('SELECT method, ltrim(path, ?), outcome FROM requests', ('/',)).fetchall()
            assert rows == [('GET', 'models', 'complete')] * (ROUNDS + 1), rows
            assert db.execute('SELECT count(*) FROM money_history').fetchone() == (ROUNDS + 1,)

    print('OK: four-shard health churn left only ordinary requests in the ledger')


if __name__ == '__main__':
    main()

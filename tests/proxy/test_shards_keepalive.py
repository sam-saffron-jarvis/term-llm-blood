"""Keep four concurrent clients on their original sockets in four-shard mode."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
import json
import sys
from threading import Barrier

from proxy_fixture import Proxy


def check(binary):
    p = Proxy(binary)
    p.env['TERM_PROXY_SHARDS'] = '4'
    with p:
        token = p.issue(name='keepalive')['token']
        headers = {'Authorization': 'Bearer ' + token,
                   'Content-Type': 'application/json', 'Connection': 'keep-alive'}
        ready = Barrier(4, timeout=10)

        def client(index):
            with closing(HTTPConnection('127.0.0.1', p.port, timeout=5)) as conn:
                conn.connect()
                pinned = conn.sock
                conn.auto_open = False  # Fail instead of silently opening another socket.
                ready.wait()
                for seq in range(6):
                    label = f'client={index} request={seq}'
                    payload = {'model': 'tiny', 'messages': [
                        {'role': 'user', 'content': label},
                    ]}
                    assert conn.sock is pinned, f'{label}: lost pinned socket'
                    conn.request('POST', '/local/chat/completions', json.dumps(payload), headers)
                    reply = conn.getresponse()
                    data = reply.read()
                    assert reply.status == 200, (label, reply.status)
                    assert conn.sock is pinned, f'{label}: response closed pinned socket'
                    assert json.loads(data) == {'echo': payload}, f'{label}: incorrect echo'

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(client, range(4)))


if __name__ == '__main__':
    check(sys.argv[1])

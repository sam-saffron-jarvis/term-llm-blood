"""SIGTERM drains a finite in-flight SSE response before exiting."""

import http.client
import json
import signal
import subprocess
import sys

from proxy_fixture import Proxy


def main(binary):
    p = Proxy(binary)
    p.gate.clear()
    with p:
        token = p.issue()['token']
        conn = http.client.HTTPConnection('127.0.0.1', p.port, timeout=5)
        try:
            conn.request('POST', '/local/chat/completions',
                         json.dumps({'model': 'tiny', 'stream': True}),
                         {'Content-Type': 'application/json',
                          'Authorization': 'Bearer ' + token,
                          'Connection': 'close'})
            with conn.getresponse() as reply:
                assert reply.status == 200, reply.status
                first = b'data: hello\n\n'
                assert reply.read(len(first)) == first

                p.proc.send_signal(signal.SIGTERM)
                try:
                    code = p.proc.wait(timeout=0.2)
                except subprocess.TimeoutExpired:
                    pass  # The held response must keep the proxy alive.
                else:
                    raise AssertionError(f'proxy exited before stream release: {code}')

                p.gate.set()
                assert reply.read() == b'data: [DONE]\n\n'
            code = p.proc.wait(timeout=5)
            assert code == 0, f'expected graceful exit, got {code}'
        finally:
            p.gate.set()
            conn.close()


if __name__ == '__main__':
    main(sys.argv[1])

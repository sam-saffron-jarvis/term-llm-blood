import http.client
import sys

from proxy_fixture import Proxy


def main(binary):
    with Proxy(binary) as p:
        conn = http.client.HTTPConnection('127.0.0.1', p.port, timeout=4)
        try:
            conn.request('GET', '/healthz')
            response = conn.getresponse()
            body = response.read()
            assert response.status == 200, (response.status, body)
            assert body.strip() == b'ok', body
        finally:
            conn.close()

        args = ('health', '--port', str(p.port))
        ready = p.cli(*args)
        assert ready.returncode == 0, (ready.returncode, ready.stdout, ready.stderr)

        p.stop()
        stopped = p.cli(*args)
        assert stopped.returncode != 0, (stopped.stdout, stopped.stderr)


if __name__ == '__main__':
    main(sys.argv[1])

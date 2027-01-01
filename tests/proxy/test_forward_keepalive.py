"""A caller can reuse its HTTP/1.1 socket after draining a chunked SSE response."""
import http.client
import json
import sys

from proxy_fixture import Proxy


def main(binary):
    with Proxy(binary) as p:
        headers = {'Authorization': 'Bearer ' + p.issue()['token']}
        conn = http.client.HTTPConnection('127.0.0.1', p.port, timeout=5)
        try:
            conn.connect()
            sock = conn.sock
            conn.request('POST', '/local/chat/completions',
                         json.dumps({'model': 'tiny', 'stream': True}),
                         {**headers, 'Content-Type': 'application/json'})
            stream = conn.getresponse()
            events = stream.read()
            assert stream.status == 200, stream.status
            assert stream.version == 11, stream.version
            assert stream.chunked, 'SSE response was not chunked'
            assert stream.headers.get_content_type() == 'text/event-stream'
            assert events == b'data: hello\n\ndata: [DONE]\n\n', events
            assert conn.sock is sock, 'downstream socket closed after SSE'

            conn.request('GET', '/local/models', headers=headers)
            assert conn.sock is sock, 'GET did not use the original downstream socket'
            models = conn.getresponse()
            body = models.read()
            assert models.status == 200, models.status
            assert models.version == 11, models.version
            assert json.loads(body) == {'data': [{'id': 'tiny'}]}, body
        finally:
            conn.close()


if __name__ == '__main__':
    main(sys.argv[1])

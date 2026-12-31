"""Chunked JSON upload followed by a pipelined health request on default proxy."""
from contextlib import closing
import http.client
import json
import sys
import time
from proxy_fixture import Proxy


class PipelineReader:
    """Share one buffer across HTTPResponse parsers, preserving read-ahead."""
    def __init__(self, stream):
        self.stream = stream

    def makefile(self, mode):
        return self

    def __getattr__(self, name):
        return getattr(self.stream, name)

    def close(self):
        pass  # The surrounding context owns the stream.


def check(binary):
    text = 'é雪🙂'
    payload = {'model': 'tiny', 'messages': [{'role': 'user', 'content': text}]}
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    split = body.index(text.encode('utf-8'))
    chunks = (body[:split + 1], body[split + 1:split + 4],
              body[split + 4:split + 7], body[split + 7:])
    with Proxy(binary) as proxy:
        caller = proxy.issue('chunked-upload')
        with closing(http.client.HTTPConnection('127.0.0.1', proxy.port, timeout=5)) as conn:
            conn.request('POST', '/local/chat/completions', iter(chunks), {
                'Authorization': 'Bearer ' + caller['token'],
                'Content-Type': 'application/json',
            }, encode_chunked=True)
            conn.send(f'GET /healthz HTTP/1.1\r\nHost: 127.0.0.1:{proxy.port}\r\n'
                      'Connection: close\r\n\r\n'.encode('ascii'))
            with conn.sock.makefile('rb') as stream:
                reader = PipelineReader(stream)
                for method, expected in [('POST', {'echo': payload}), ('GET', b'ok')]:
                    reply = http.client.HTTPResponse(reader, method=method)
                    reply.begin()
                    assert reply.status == 200, (method, reply.status)
                    data = reply.read()
                    assert (json.loads(data) if method == 'POST' else data.strip()) == expected
        (method, target, raw_headers, forwarded), = proxy.seen
        assert (method, target) == ('POST', '/v1/chat/completions')
        headers = {key.lower(): value for key, value in raw_headers.items()}
        assert 'transfer-encoding' not in headers
        assert headers.get('content-length') == str(len(forwarded))
        assert json.loads(forwarded) == payload
        deadline = time.monotonic() + 5
        while True:
            status, history = proxy.api('GET', '/_proxy/api/requests')
            assert status == 200, status
            rows = history['requests'] or []
            assert len(rows) <= 1, 'unexpected additional ledger record'
            if rows and rows[0]['outcome'] == 'complete':
                row = rows[0]
                assert (row['caller_id'], row['route'], row['method'], row['status']) == (
                    caller['caller']['id'], 'local', 'POST', 200)
                return
            assert time.monotonic() < deadline, 'upload did not complete in the ledger'
            time.sleep(0.02)

if __name__ == '__main__':
    check(sys.argv[1])

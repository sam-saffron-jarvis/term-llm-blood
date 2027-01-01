"""Check native upstream media classification and keep-alive boundaries."""
import http.client
import sys
from contextlib import closing

from proxy_fixture import Proxy


p = Proxy(sys.argv[1])
p.env['TERM_PROXY_NATIVE'] = '1'
json_body = b'{"data":[{"id":"tiny"}]}'
sse_body = b'data: {"choices":[]}\n\ndata: [DONE]\n\n'
cases = [
    ('HTTP/1.1', 'Application/JSON; charset=UTF-8', 'keep-alive', True,
     json_body, 'application/json', True),
    ('HTTP/1.1', 'Text/Event-Stream; charset=utf-8', 'disclose', True,
     sse_body, 'text/event-stream', True),
    ('HTTP/1.1', 'application/jsonish', 'keep-alive,\tClOsE', True,
     b'opaque', 'application/octet-stream', False),
    ('HTTP/1.0', 'application/json', 'keep-alive', True,
     json_body, 'application/json', False),
    ('HTTP/1.1', None, None, False, b'opaque', 'application/octet-stream', False),
    ('HTTP/1.1', 'application/json', None, True, json_body, 'application/json', True),
]


class Up(p.up.RequestHandlerClass):
    protocol_version = 'HTTP/1.1'

    def do_GET(self):
        if self.path != '/v1/models' or self.headers.get('Authorization') != 'Bearer ' + p.key:
            self.send_error(400)
            return
        version, media, connection, sized, body, _, _ = cases[len(p.seen)]
        p.seen.append(self.client_address[1])
        self.protocol_version = version
        self.send_response(200)
        if media is not None:
            self.send_header('cOnTeNt-TyPe', media)
        if connection is not None:
            self.send_header('cOnNeCtIoN', connection)
        if sized:
            self.send_header('Content-Length', str(len(body)))
        else:
            self.close_connection = True
        self.end_headers()
        self.wfile.write(body)


p.up.RequestHandlerClass = Up
with p, closing(http.client.HTTPConnection('127.0.0.1', p.port, timeout=4)) as client:
    headers = {'Authorization': 'Bearer ' + p.issue()['token'], 'Content-Length': '0'}
    for i, (_, _, _, _, expected_body, expected_type, _) in enumerate(cases):
        client.request('GET', '/local/models', headers=headers)
        with client.getresponse() as response:
            assert response.status == 200, (i, response.status)
            media = response.getheader('Content-Type', '').split(';', 1)[0].strip().lower()
            assert media == expected_type, (i, media, expected_type)
            assert response.read() == expected_body, i
        assert len(p.seen) == i + 1, i
        if i:
            assert (p.seen[i] == p.seen[i - 1]) == cases[i - 1][-1], i

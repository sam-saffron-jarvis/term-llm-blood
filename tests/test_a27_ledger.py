import sys
import time
from http.server import BaseHTTPRequestHandler

from proxy_fixture import Proxy


USAGE = {'model': 'tiny', 'usage': {'prompt_tokens': 13, 'completion_tokens': 7}}
OPAQUE = 'opaque synthetic success\n'
FIELDS = {'requests', 'complete', 'errors', 'sent', 'received', 'usage_records', 'input', 'output'}


def await_totals(proxy, complete):
    deadline = time.monotonic() + 3
    while True:
        totals = proxy.state()["totals"]
        assert set(totals) == FIELDS, set(totals)
        assert all(type(value) is int for value in totals.values()), totals
        if totals['complete'] >= complete or time.monotonic() >= deadline:
            assert totals['complete'] == complete, totals
            assert totals['requests'] == complete and totals['errors'] == 0, totals
            assert (totals['usage_records'], totals['input'], totals['output']) == (1, 13, 7), totals
            return totals
        time.sleep(.02)


def main(binary):
    import json

    proxy = Proxy(binary,meter=True)

    class Upstream(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            opaque = request['messages'][0]['content'] == 'opaque'
            body = OPAQUE.encode() if opaque else json.dumps(USAGE).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/octet-stream' if opaque else 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    proxy.up.RequestHandlerClass = Upstream
    with proxy:
        token = proxy.issue()['token']
        path = '/local/chat/completions'
        request = {'model': 'tiny', 'messages': [{'role': 'user', 'content': 'usage'}]}
        assert proxy.api('POST', path, request, token=token) == (200, USAGE)
        first = await_totals(proxy, 1)
        request['messages'][0]['content'] = 'opaque'
        assert proxy.api('POST', path, request, token=token) == (200, OPAQUE)
        second = await_totals(proxy, 2)
        for field in ('sent', 'received'):
            assert second[field] > first[field] > 0, (field, first[field], second[field])


if __name__ == '__main__':
    main(sys.argv[1])

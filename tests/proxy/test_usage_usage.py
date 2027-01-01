"""Request history retains token counts, not synthetic completion content."""
import json
import sys
from http.server import BaseHTTPRequestHandler

from proxy_fixture import Proxy


PROMPT = 'a24-synthetic-request-text'
REPLY = 'a24-synthetic-response-text'
PRIVATE = 'a24-synthetic-usage-text'


class Completion(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != '/v1/chat/completions':
            self.send_error(404)
            return
        self.rfile.read(int(self.headers['Content-Length']))
        body = json.dumps({
            'id': 'chatcmpl-a24', 'object': 'chat.completion',
            'created': 1, 'model': 'gpt-4o-mini',
            'choices': [{'index': 0, 'finish_reason': 'stop',
                         'message': {'role': 'assistant', 'content': REPLY}}],
            'usage': {'prompt_tokens': 13, 'completion_tokens': 5,
                      'total_tokens': 18, 'price': 123, 'note': PRIVATE},
        }).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main(binary):
    with Proxy(binary,meter=True) as p:
        p.up.RequestHandlerClass = Completion
        token = p.issue()['token']
        status, completion = p.api('POST', '/local/chat/completions', {
            'model': 'gpt-4o-mini',
            'messages': [{'role': 'user', 'content': PROMPT}],
        }, token=token)
        assert status == 200, status
        assert completion['choices'][0]['message']['content'] == REPLY

        status, history = p.api('GET', '/_proxy/api/requests?method=POST')
        assert status == 200, status
        rows = history['requests']
        assert len(rows) == 1, rows
        usage = rows[0]['usage']['usage']
        if 'input' in usage:
            assert (usage['input'], usage['output']) == (13, 5), usage
            allowed = {'input', 'output', 'total', 'cached_input',
                       'cache_write', 'reasoning'}
        else:
            assert (usage['prompt_tokens'], usage['completion_tokens']) == (13, 5), usage
            allowed = {'prompt_tokens', 'completion_tokens', 'total_tokens'}
        assert usage.keys() <= allowed, usage
        assert all(type(count) is int for count in usage.values()), usage
        assert usage.get('total', usage.get('total_tokens', 18)) == 18, usage
        serialized = json.dumps(history)
        assert all(marker not in serialized for marker in (PROMPT, REPLY, PRIVATE))


if __name__ == '__main__':
    main(sys.argv[1])

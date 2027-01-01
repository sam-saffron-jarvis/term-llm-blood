"""Blood-only request admission tests for the A49 Chat Completions route."""

import json
from pathlib import Path
import sys

from completions_fixture import Scenario


ENDPOINT = '/audit/v1/chat/completions'
JSON_HEADERS = {'Content-Type': 'application/json'}
PROMPT = 'a49 request admission control'
MESSAGES = [{'role': 'user', 'content': PROMPT}]
VALID = json.dumps({'messages': MESSAGES}).encode('utf-8')


def reject(scenario, label, expected, method, body=None, headers=None):
    status, response_headers, payload = scenario.request(
        method, ENDPOINT, body, headers=headers,
    )
    assert not scenario.posts, f'{label}: rejected request reached upstream'
    assert status == expected, f'{label}: expected {expected}, got {status}'
    return response_headers, payload


def main(binary):
    with Scenario(binary) as scenario:
        for method, body in (('GET', None), ('HEAD', None), ('PUT', VALID)):
            headers, payload = reject(
                scenario, method, 405, method, body, JSON_HEADERS,
            )
            assert headers.get('allow') == 'POST', (method, headers)
            if method == 'HEAD':
                assert not payload, 'HEAD returned a body'

        for label, headers in (
            ('missing media type', {}),
            ('plain text media type', {'Content-Type': 'text/plain'}),
            ('JSON prefix is not a media type match', {'Content-Type': 'application/jsonp'}),
        ):
            reject(scenario, label, 415, 'POST', VALID, headers)

        cases = (
            ('truncated object', VALID[:-1]),
            ('second JSON document', VALID + b' {}'),
            ('trailing garbage', VALID + b' trailing'),
            ('duplicate top-level key', VALID[:-1] + b',"stream":false,"stream":false}'),
            ('duplicate message key', b'{"messages":[{"role":"user","role":"user","content":"text"}]}'),
            ('missing messages', b'{"stream":false}'),
            ('empty messages', b'{"messages":[]}'),
            ('string stream', VALID[:-1] + b',"stream":"false"}'),
            ('null stream', VALID[:-1] + b',"stream":null}'),
            ('numeric stream', VALID[:-1] + b',"stream":0}'),
        )
        for label, body in cases:
            _, payload = reject(scenario, label, 400, 'POST', body, JSON_HEADERS)
            error = json.loads(payload)['error']
            assert error.get('type') == 'invalid_request_error', (label, error)
            assert error.get('message'), (label, error)
            if label in ('missing messages', 'empty messages'):
                assert error['message'] == 'messages is required', (label, error)

        status, _, payload = scenario.request(
            'POST', ENDPOINT, VALID,
            headers={'Content-Type': 'application/json; charset=utf-8'},
        )
        assert status == 200, f'JSON with charset: expected 200, got {status}'
        choice, = json.loads(payload)['choices']
        assert choice['message']['content'] == 'hello world', choice
        # The valid control must be the only upstream POST for the whole matrix.
        assert len(scenario.posts) == 1, f'expected one upstream POST, got {len(scenario.posts)}'
        assert scenario.posts[0]['messages'] == MESSAGES, scenario.posts[0]


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    main(sys.argv[1])

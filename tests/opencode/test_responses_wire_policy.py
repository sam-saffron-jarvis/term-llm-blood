#!/usr/bin/env python3
"""Check OpenCode Go allowed_models on the native Responses wire."""

import json
from pathlib import Path
import sys

from opencode_fixture import OC, resp

PROVIDER = 'opencode-go'
PLAIN = 'grok-4.7'
WIRE_MODEL = 'gpt-6-luna'
SUFFIXED = WIRE_MODEL + '-high'
DISCOVERY = '/_proxy/client/v2/providers'


def ask(f, model):
    return f.run('ask', '--text', '--no-spinner', '-p', f'{PROVIDER}:{model}', 'hello')


def requests_since(f, start):
    return [(r['method'], r['path']) for r in f.requests[start:]]


def check(binary):
    with OC(binary) as f:
        f.config.write_text(
            'providers:\n'
            f'  {PROVIDER}:\n'
            '    enabled: true\n'
            f'    allowed_models: [{PLAIN}, {SUFFIXED}]\n'
            'proxy:\n'
            f'  providers: [{PROVIDER}]\n'
            f'  url: "{f.url}"\n'
            f'  token: "{f.token}"\n'
            'sessions:\n'
            '  enabled: false\n',
            encoding='utf-8',
        )
        f.catalog['data'] = [{'id': WIRE_MODEL}, {'id': PLAIN}, {'id': 'gpt-5.6-luna'}]

        listed = f.run('models', '-p', PROVIDER, '--json')
        assert listed.returncode == 0, listed
        assert [row['id'] for row in json.loads(listed.stdout)] == [PLAIN], listed
        assert requests_since(f, 0) == [
            ('GET', DISCOVERY), ('GET', '/fixture/oc/models'),
        ], f.requests

        # Entries match exactly: a base does not admit its suffix, nor does a
        # suffixed entry admit the base, other efforts, or other models.
        start = len(f.requests)
        for model in (PLAIN + '-high', WIRE_MODEL, WIRE_MODEL + '-low', 'gpt-5.6-luna-high'):
            denied = ask(f, model)
            assert denied.returncode != 0 and not denied.stdout, denied
            assert 'allowed_models' in denied.stderr.lower(), denied
            assert not f.posts and not f.requests[start:], (model, f.requests[start:])

        for selected, wire, effort in ((PLAIN, PLAIN, None), (SUFFIXED, WIRE_MODEL, 'high')):
            start = len(f.requests)
            f.turns = [resp('policy admitted')]
            admitted = ask(f, selected)
            assert admitted.returncode == 0 and admitted.stdout.strip() == 'policy admitted', admitted
            assert requests_since(f, start) == [
                ('GET', DISCOVERY), ('POST', '/fixture/oc/responses'),
            ], f.requests[start:]
            body = f.posts[-1]['body']
            assert body['model'] == wire, body
            if effort is not None:
                assert body.get('reasoning', {}).get('effort') == effort, body


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(sys.argv[1])
    print('OK: OpenCode Go Responses enforces exact allowed_models before network')

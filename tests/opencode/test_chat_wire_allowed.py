#!/usr/bin/env python3
"""Check native OpenCode Go allowed_models with an isolated executable."""

import json
from pathlib import Path
import sys

from opencode_fixture import OC, answer


PROVIDER = 'opencode-go'
PLAIN = 'glm-5.3'
WIRE_MODEL = 'glm-5.4'
SUFFIXED = WIRE_MODEL + '-high'
DISCOVERY = '/_proxy/client/v2/providers'


def ask(f, model):
    return f.run('ask', '--text', '--no-spinner', '-p', f'{PROVIDER}:{model}', 'hello')


def requests_since(f, start):
    return [(r['method'], r['path']) for r in f.requests[start:]]


def check(binary):
    # OC copies only the executable, so success cannot rely on an SDK sibling.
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
        f.catalog['data'] = [{'id': WIRE_MODEL}, {'id': PLAIN}]

        listed = f.run('models', '-p', PROVIDER, '--json')
        assert listed.returncode == 0, listed
        assert [row['id'] for row in json.loads(listed.stdout)] == [PLAIN], listed
        assert requests_since(f, 0) == [
            ('GET', DISCOVERY), ('GET', '/fixture/oc/models'),
        ], f.requests

        # Allowing the base does not admit its suffix, nor does allowing a
        # suffix admit the wire ID that it resolves to.
        start = len(f.requests)
        for model in (PLAIN + '-high', WIRE_MODEL):
            denied = ask(f, model)
            assert denied.returncode != 0 and not denied.stdout, denied
            assert 'allowed_models' in denied.stderr.lower(), denied
            assert not f.posts and not f.requests[start:], (model, f.requests[start:])

        for selected, wire in ((PLAIN, PLAIN), (SUFFIXED, WIRE_MODEL)):
            start = len(f.requests)
            f.turns.append(answer('policy admitted'))
            admitted = ask(f, selected)
            assert admitted.returncode == 0 and admitted.stdout.strip() == 'policy admitted', admitted
            assert requests_since(f, start) == [
                ('GET', DISCOVERY), ('POST', '/fixture/oc/chat/completions'),
            ], f.requests[start:]
            body = f.posts[-1]['body']
            assert body['model'] == wire, body
            if selected == SUFFIXED:
                assert body['reasoning_effort'] == 'high', body


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(sys.argv[1])
    print('OK: OpenCode Go filters the catalog and enforces exact selectors without the SDK')

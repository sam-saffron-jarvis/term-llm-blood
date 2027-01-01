#!/usr/bin/env python3
"""Check exact OpenCode Go allowed_models on the native Messages route."""

import sys

from opencode_fixture import OC, msg


def check(binary):
    with OC(binary) as f:
        f.config.write_text(
            'providers:\n'
            '  opencode-go:\n'
            '    enabled: true\n'
            '    model: qwen3.8-max-low\n'
            '    allowed_models: [qwen4-max-low]\n'
            'proxy:\n'
            '  providers: [opencode-go]\n'
            f'  url: "{f.url}"\n'
            f'  token: "{f.token}"\n'
            'sessions:\n'
            '  enabled: false\n',
            encoding='utf-8',
        )

        def ask(selector):
            return f.run('ask', '--text', '--no-spinner', '-p', selector, 'hello')

        # An allowed suffix admits neither the base nor an alternate effort.
        # A provider-only selector also checks the configured model before I/O.
        for selector in ('opencode-go:qwen4-max', 'opencode-go:qwen4-max-high', 'opencode-go'):
            denied = ask(selector)
            assert denied.returncode != 0 and not denied.stdout, denied
            assert 'allowed_models' in denied.stderr.lower(), denied
            assert not f.requests, (selector, f.requests)

        f.turns = [msg('policy admitted')]
        admitted = ask('opencode-go:qwen4-max-low')
        assert admitted.returncode == 0 and admitted.stdout.strip() == 'policy admitted', admitted
        assert [(r['method'], r['path']) for r in f.requests] == [
            ('GET', '/_proxy/client/v2/providers'),
            ('POST', '/fixture/oc/messages/v1/messages'),
        ], f.requests
        body = f.posts[0]['body']
        assert body['model'] == 'qwen4-max', body
        assert body['output_config']['effort'] == 'low', body


if __name__ == '__main__':
    check(sys.argv[1])
    print('OK: OpenCode Go Messages enforces exact allowed_models before network')

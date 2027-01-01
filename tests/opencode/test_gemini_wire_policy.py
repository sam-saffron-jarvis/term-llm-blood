#!/usr/bin/env python3
"""Check exact OpenCode Go allowed_models on the native Gemini route."""

import sys

from opencode_fixture import OC, gem


def check(binary):
    with OC(binary) as f:
        f.config.write_text(
            'providers:\n'
            '  opencode-go:\n'
            '    enabled: true\n'
            '    model: gemini-4-argon-high\n'
            '    allowed_models: [gemini-4-argon-low]\n'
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

        # Neither the bare ID nor another effort is admitted by the allowed suffix.
        for selector in ('opencode-go:gemini-4-argon', 'opencode-go:gemini-4-argon-high', 'opencode-go'):
            denied = ask(selector)
            assert denied.returncode != 0 and not denied.stdout, denied
            assert 'allowed_models' in denied.stderr.lower(), denied
            assert not f.requests, (selector, f.requests)

        f.turns = [gem('policy admitted')]
        admitted = ask('opencode-go:gemini-4-argon-low')
        assert admitted.returncode == 0 and admitted.stdout.strip() == 'policy admitted', admitted
        assert [(r['method'], r['path']) for r in f.requests] == [
            ('GET', '/_proxy/client/v2/providers'),
            ('POST', '/fixture/oc/gemini/models/gemini-4-argon:streamGenerateContent?alt=sse'),
        ], f.requests
        body = f.posts[0]['body']
        assert 'model' not in body, body
        assert body['generationConfig']['thinkingConfig']['thinkingLevel'] == 'LOW', body


if __name__ == '__main__':
    check(sys.argv[1])
    print('OK: OpenCode Go Gemini enforces exact allowed_models before network')

#!/usr/bin/env python3
"""Check bare Gemini IDs and thinking suffixes on the native no-tools route."""
import sys
from opencode_fixture import OC, gem

MODELS = ('gemini-4-argon', 'gemini-4-argon-contributor')
LEVELS = (None, 'LOW', 'MEDIUM', 'HIGH')

with OC(sys.argv[1]) as f:
    for model in MODELS:
        for level in LEVELS:
            selected = f'{model}-{level.lower()}' if level else model
            before = len(f.posts)
            f.turns = [gem('received')]
            r = f.run('ask', '--text', '--no-spinner', '-p', 'opencode-go:' + selected,
                      'matrix test')
            assert r.returncode == 0 and r.stdout.strip() == 'received', (selected, r.stdout, r.stderr)
            assert len(f.posts) == before + 1, (selected, f.posts[before:])
            post = f.posts[-1]
            path = f'/fixture/oc/gemini/models/{model}:streamGenerateContent?alt=sse'
            assert post['path'] == path, (selected, post['path'])

            body = post['body']
            assert not {'model', 'stream', 'tools', 'toolConfig'}.intersection(body), (selected, body)
            config = body.get('generationConfig', {})
            if level is None:
                assert 'thinkingConfig' not in config, (selected, body)
            else:
                assert config.get('thinkingConfig') == {'thinkingLevel': level}, (selected, body)

print('OK: all eight native Gemini selectors without tools')

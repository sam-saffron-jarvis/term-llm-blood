#!/usr/bin/env python3
"""Check native Messages base IDs, supported suffixes, and output limits."""
import sys
from opencode_fixture import OC, msg

CASES = [
    ('claude-haiku-5-5', 128000, 'low medium high xhigh max'),
    ('minimax-m2.7', 131072, ''),
    ('minimax-m3', 131072, ''),
    ('qwen3.7-plus', 65536, 'high max'),  # Budget-based fallback.
    ('qwen3.8-flash', 131072, 'low medium xhigh'),
    ('qwen3.8-max', 131072, 'low medium xhigh'),
    ('qwen4-max', 262144, 'low high xhigh'),
]
PATH = '/fixture/oc/messages/v1/messages'

with OC(sys.argv[1]) as f:
    def check(model, effort, maximum, *args):
        selected = f'{model}-{effort}' if effort else model
        before = len(f.posts)
        f.turns = [msg('received')]
        r = f.run('ask', '--text', '--no-spinner', '-p', 'opencode-go:' + selected,
                  *args, 'matrix test')
        assert r.returncode == 0 and r.stdout.strip() == 'received', (selected, r.stdout, r.stderr)
        assert len(f.posts) == before + 1, (selected, f.posts[before:])
        post = f.posts[-1]
        assert post['path'] == PATH, (selected, post['path'])
        body = post['body']
        assert body['model'] == model and body['max_tokens'] == maximum, (selected, body)

        thinking = None
        output = {'effort': effort} if effort else None
        if model == 'claude-haiku-5-5':
            thinking = {'type': 'adaptive', 'display': 'summarized', 'block_binding': {'prefix_mismatch_behavior': 'drop_block'}}
        elif model == 'qwen3.7-plus' and effort:
            thinking = {'type': 'enabled', 'budget_tokens': {'high': 16000, 'max': 31999}[effort]}
            output = None
        for key, expected in (('thinking', thinking), ('output_config', output)):
            assert (key not in body if expected is None else body.get(key) == expected), (selected, body)

    for model, limit, efforts in CASES:
        default = limit if model == 'claude-haiku-5-5' else 32000
        check(model, '', default)
        for effort in efforts.split() or ['']:
            check(model, effort, limit, '--max-output-tokens', str(limit + 1))
    print(f'OK: {len(CASES)} Messages IDs, supported efforts, and output limits')

#!/usr/bin/env python3
"""Loop all base Responses selectors plus one manual supported effort each."""
import sys
from opencode_fixture import OC, resp

# Manual table: each Responses base ID from oc_rules with one supported effort.
CASES = [
    ('crouton-alpha-free', 'low'),
    ('gpt-5.6-luna', 'high'),
    ('gpt-6-luna', 'medium'),
    ('grok-4.7', 'xhigh'),
    ('muse-ember-1.1', 'minimal'),
    ('muse-ember-1.1-free', 'high'),
    ('muse-spark-1.2-contributor', 'xhigh'),
    ('muse-spark-1.3-contributor', 'low'),
    ('subq-savant-1.4', 'max'),
    ('subq-savant-1.4-free', 'high'),
    ('subq-savant-1.5', 'low'),
]
PATH = '/fixture/oc/responses'

with OC(sys.argv[1]) as f:
    def ask(selected):
        f.turns = [resp('received')]
        r = f.run('ask', '--text', '--no-spinner', '-p', 'opencode-go:' + selected, 'matrix test')
        assert r.returncode == 0 and r.stdout.strip() == 'received', (selected, r.stdout, r.stderr)
        post = f.posts[-1]
        assert post['method'] == 'POST' and post['path'] == PATH, (selected, post['path'])
        return post['body']

    for model, effort in CASES:
        body = ask(model)
        assert body['model'] == model, (model, body)
        assert 'reasoning' not in body, (model, body)
        body = ask(model + '-' + effort)
        assert body['model'] == model, (model, effort, body)
        assert body['reasoning']['effort'] == effort, (model, effort, body)
    assert len(f.posts) == len(CASES) * 2, len(f.posts)
    assert all(p['path'] == PATH for p in f.posts), [p['path'] for p in f.posts]
    assert all(r['method'] == 'GET' or r['path'] == PATH for r in f.requests), f.requests
    print(f'OK: {len(CASES)} Responses IDs bare and with one effort each')

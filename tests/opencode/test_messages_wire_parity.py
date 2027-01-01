"""Capture actual Go and Blood Messages requests through the same loopback grant."""
from opencode_fixture import OC, msg
import os
import subprocess
import sys


def capture(binary, model, effort, options):
    with OC(binary) as f:
        f.catalog = {'data': [{'id': model}]}
        f.metadata = {'opencode-go': {'npm': '@ai-sdk/openai-compatible', 'models': {model: {
            'id': model, 'provider': {'npm': '@ai-sdk/anthropic'},
            'reasoning_options': [options], 'limit': {'output': 128000 if 'haiku' in model else 65536},
        }}}}
        f.env['OPENCODE_CATALOG_BASE_URL'] = f.url
        args = ['ask', '--no-session', '--text', '-m', 'Answer briefly.', '-p',
                f'opencode-go:{model}-{effort}', 'fixture request']
        def send(exe):
            f.turns = [msg('ok')]
            n = len(f.posts)
            r = subprocess.run([exe, *args], cwd=f.root, env=f.env, capture_output=True,
                               text=True, stdin=subprocess.DEVNULL, timeout=20)
            assert r.returncode == 0 and r.stdout.strip() == 'ok', (model, r.stderr)
            post, = f.posts[n:]
            headers, body = post['headers'], post['body']
            assert headers['x-api-key'] == f.token and 'authorization' not in headers
            assert headers['x-opencode-client'] == 'term-llm' and headers['x-opencode-session']
            # Cache hints and user-agent are client-specific. Compare protocol fields.
            return (post['path'], headers['anthropic-version'], body['model'], body['stream'],
                    body['max_tokens'], headers.get('anthropic-beta'), body.get('thinking'), body.get('output_config'),
                    body['system'][0]['text'], body['messages'][0]['content'][0]['text'])
        actual = send(f.binary)
        assert actual[0] == '/fixture/oc/messages/v1/messages' and actual[2] == model
        if go := os.getenv('GO_TERM_LLM'):
            expected = send(go)
            assert actual == expected, (actual, expected)
            assert any(q['path'] == '/api.json' for q in f.requests)
        print('Messages', model, effort, 'Go differential' if go else 'Blood only', 'OK')


for name in ['qwen4-max', 'claude-haiku-5-5']:
    capture(sys.argv[1], name, 'low', {'type': 'effort', 'values': ['low', 'high']})
capture(sys.argv[1], 'qwen3.7-plus', 'high', {'type': 'budget_tokens', 'max': 262144})

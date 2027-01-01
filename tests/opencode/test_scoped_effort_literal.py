#!/usr/bin/env python3
"""Exercise scoped literal precedence, advertised limits and effective model policy."""

import json
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True
from opencode_fixture import OC, answer, msg, resp
from test_scoped_controls import Catalog

PROVIDER = 'opencode-go'
BASE = 'selector-proof-402'
HIGH = BASE + '-high'
MAX = BASE + '-max'
VARIANT = BASE + '-tUrBo'
BUDGET = 'selector-budget-402'
DISCOVERY = ('GET', '/_proxy/client/v2/providers')
MODELS = ('GET', '/fixture/oc/models')
CHAT = '/fixture/oc/chat/completions'
RESPONSES = '/fixture/oc/responses'
MESSAGES = '/fixture/oc/messages/v1/messages'
PUBLIC = ('GET', '/metadata/api.json')
DIRECT_KEY = 'synthetic-selector-direct-key'
PROMPT = 'Return a marker from the scoped transport.'
REPLY = 'Scoped selector marker.'


def configure(f, allowed):
    f.config.write_text(f'''default_provider: {PROVIDER}
provider_discovery: config
providers:
  {PROVIDER}:
    type: {PROVIDER}
    model: {BASE}
    base_url: "{f.url}/blocked-direct"
    api_key: "{DIRECT_KEY}"
    allowed_models: {json.dumps(allowed)}
proxy:
  url: "{f.url}"
  token: "{f.token}"
  providers: [{PROVIDER}]
''', encoding='utf-8')
    f.config.chmod(0o600)


def setup(f, public):
    efforts = {'type': 'effort', 'values': [' HIGH ', 'max', 'Turbo', 'turbo', '']}
    rows = (
        (BASE, '@ai-sdk/openai-compatible', 850, efforts),
        (HIGH, '@ai-sdk/openai', 3300, None),
        (MAX, '@ai-sdk/openai-compatible', 4100, None),
        (BUDGET, '@ai-sdk/anthropic', 1900,
         {'type': 'budget_tokens', 'min': 1200, 'max': 3000}),
    )
    f.catalog = {'data': [{'id': model} for model, _, _, _ in rows]}
    public.body = json.dumps({PROVIDER: {'models': {
        model: {'id': model, 'provider': {'npm': npm}, 'limit': {'output': limit},
                'reasoning_options': [option] if option else []}
        for model, npm, limit, option in rows
    }}}).encode('utf-8')
    f.env.update(PATH=str(f.binary.parent), OPENCODE_CATALOG_BASE_URL=public.origin + '/metadata')
    # The catalog origin also acts as a non-forwarding external proxy sink.
    for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
        f.env[name] = f.env[name.lower()] = public.origin


def ask(f, public, selected, allowed, limit, turn):
    configure(f, allowed)
    f.requests.clear()
    f.posts.clear()
    public.requests.clear()
    f.turns[:] = [turn(REPLY)]
    args = [str(f.binary), 'ask', '--text', '--no-spinner', '--no-session',
            '--no-search', '--tools', 'none', '-p', f'{PROVIDER}:{selected}']
    if limit:
        args += ['--max-output-tokens', str(limit)]
    result = subprocess.run([*args, PROMPT], cwd=f.root, env=f.env, text=True,
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=6)
    for secret in (f.token, DIRECT_KEY):
        assert secret not in result.stdout + result.stderr, 'fixture credential leaked to CLI'
    return result


def trace(f, public):
    catalog = [(method, path) for method, path, _, _ in public.requests]
    for _, _, headers, body in public.requests:
        assert body == b''
        assert not {'authorization', 'proxy-authorization', 'x-api-key', 'x-goog-api-key',
                    'cookie', 'session_id'}.intersection(headers)
        assert not any(k.startswith(('x-opencode-', 'x-term-llm-proxy')) for k in headers)
        assert all(secret not in json.dumps(headers) for secret in (f.token, DIRECT_KEY, PROMPT))
    return [(r['method'], r['path']) for r in f.requests], catalog


def stream(f, public, selected, allowed, *, path, model, maximum, limit=7777):
    result = ask(f, public, selected, allowed, limit,
                 {CHAT: answer, RESPONSES: resp, MESSAGES: msg}[path])
    actual = trace(f, public)
    assert result.returncode == 0 and result.stdout.strip() == REPLY, (selected, result, actual)
    assert actual == ([DISCOVERY, MODELS, ('POST', path)], [PUBLIC]), (selected, actual)
    assert not f.turns
    post, = f.posts
    body = post['body']
    assert body['model'] == model and body['stream'] is True, (selected, body)
    key = 'max_output_tokens' if path == RESPONSES else 'max_tokens'
    assert body.get(key) == maximum, (selected, key, maximum, body)
    for entry in f.requests[:2]:
        assert entry['headers']['authorization'] == 'Bearer ' + f.token
    if path == MESSAGES:
        assert post['headers']['x-api-key'] == f.token
    else:
        assert post['headers']['authorization'] == 'Bearer ' + f.token
    assert DIRECT_KEY not in json.dumps(body) and PROMPT in json.dumps(body)
    return body


def denied(f, public, selected, allowed, *, preflight):
    result = ask(f, public, selected, allowed, 7777, answer)
    private, catalog = trace(f, public)
    assert result.returncode != 0 and not result.stdout, (selected, allowed, result)
    assert 'allowed_models' in result.stderr, (selected, allowed, result)
    assert not f.posts and f.turns == [answer(REPLY)], (selected, allowed, private)
    if preflight:
        assert not private and not catalog, (selected, allowed, private, catalog)
    else:
        # Resolving which wire model needs authorization can take the normal
        # scoped/public lookup, but no retries, alternate route or inference.
        assert private in ([], [DISCOVERY], [DISCOVERY, MODELS]), (selected, allowed, private)
        assert catalog in ([], [PUBLIC]), (selected, allowed, catalog)


def check(binary):
    with OC(binary) as f, Catalog().listen() as public:
        assert not f.binary.samefile(binary) and not f.binary.is_symlink()
        setup(f, public)
        # Plain selected ID is the control inherited from plain scoped routing. Its exact cap is intentionally
        # smaller than either of the independently advertised literal IDs.
        base = stream(f, public, BASE, [BASE], path=CHAT, model=BASE, maximum=850)
        assert 'reasoning_effort' not in base

        high = stream(f, public, HIGH, [HIGH], path=RESPONSES, model=HIGH, maximum=3300)
        assert 'reasoning' not in high and 'messages' not in high
        # Scope can match case-insensitively, while local approval and the
        # actual literal sent on the wire retain the user's exact spelling.
        mixed = MAX.removesuffix('-max') + '-mAx'
        maximum = stream(f, public, mixed, [mixed], path=CHAT, model=mixed, maximum=4100)
        assert 'reasoning_effort' not in maximum
        denied(f, public, mixed, [MAX], preflight=True)
        denied(f, public, HIGH, [BASE], preflight=True)

        variant = stream(f, public, VARIANT, [BASE, VARIANT], path=CHAT, model=BASE, maximum=850)
        assert variant.get('reasoning_effort') == 'turbo', variant
        denied(f, public, VARIANT, [BASE], preflight=True)
        denied(f, public, VARIANT, [VARIANT], preflight=False)
        denied(f, public, BASE, [VARIANT], preflight=True)

        # Messages defaults to the advertised output; metadata bounds the
        # maximum thinking budget, then a smaller requested output can further
        # reduce it. The min of 1200 lifts high above half of (1900 - 1).
        for suffix, limit, output, thinking in (
            ('hIgH', None, 1900, 1200), ('max', 7777, 1900, 1899), ('max', 1000, 1000, 999),
        ):
            selected = f'{BUDGET}-{suffix}'
            body = stream(f, public, selected, [BUDGET, selected], path=MESSAGES,
                          model=BUDGET, maximum=output, limit=limit)
            assert body.get('thinking') == {'type': 'enabled', 'budget_tokens': thinking}, body
            assert 'output_config' not in body
        assert list(f.binary.parent.iterdir()) == [f.binary]


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute() or not Path(sys.argv[1]).is_file():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    check(sys.argv[1])
    print('PASS: scoped literal selectors win, exact approval covers launch and wire IDs, and output budgets are bounded')

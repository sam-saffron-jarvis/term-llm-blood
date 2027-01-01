#!/usr/bin/env python3
"""Standalone named profile journeys on blocked-egress, disposable loopback peers."""

import json
from pathlib import Path
import sys
from uuid import uuid4

sys.dont_write_bytecode = True
from recovery_fixture import watch_effect
from web_agent_fixture import receipt, tool_names
from opencode_fixture import OC, answer, call, gem, resp
from test_named_direct_controls import (Catalog, GET, NAME, POST, PROMPT, REPLY, TOKEN, ask,
                               configure, invoke, isolated, trace)


def read_with_effort(f, sink, family, model):
    selector = model + '-high'
    get = [GET] if family == 'opencode-go' else []
    f.catalog = {'data': [{'id': model}, {'id': 'non-selected-id'}]}
    configure(f, sink, family, selector)
    ask(f, sink, 'wire ID requires its own allowance', selector, get, error='allowed_models')
    configure(f, sink, family, selector, allowed=[model, selector], role_models=[f'{NAME}:{selector}'])
    ask(f, sink, 'agent wire allowance', selector, get, role='developer', error='allowed_models')
    configure(f, sink, family, selector, allowed=[model, selector])

    # Resolve the default from this block, not the type key or another profile.
    info = invoke(f, sink, ['providers', NAME, '--json'])
    assert info.returncode == 0, info
    profile = json.loads(info.stdout)
    assert profile['name'] == NAME and profile['type'] == family and not profile['is_builtin']
    assert not f.requests and not sink.requests
    stale = invoke(f, sink, ['models', '--stale', '--json'])
    assert stale.returncode == 0 and selector in [row['id'] for row in json.loads(stale.stdout)], stale
    assert not f.requests and not sink.requests
    live = invoke(f, sink, ['models'])
    assert live.returncode == 0 and NAME in live.stdout and model in live.stdout, live
    assert 'non-selected-id' not in live.stdout
    trace(f, sink, 'live text listing', [GET], TOKEN)

    path = f.root / 'sample.txt'
    selected, outside = uuid4().hex, uuid4().hex
    path.write_text(f'{outside}\n{selected}\n{outside}\n', encoding='utf-8')
    args = {'path': path.name, 'start_line': 2, 'end_line': 2}
    ident = 'read_' + uuid4().hex
    with watch_effect(path, opens=True) as opened:
        result = invoke(f, sink, ['ask', '--porcelain', '--no-session', '--no-search', '--tools', 'read_file',
                                  '--approval', 'prompt', PROMPT], [call('read_file', args, ident), answer(REPLY)])
        assert result.returncode == 0 and result.stdout.strip() == REPLY, result
        assert opened(), 'expected the authorized local read'
    trace(f, sink, 'default named tool replay', [*get, POST, POST], TOKEN)
    first, follow = [p['body'] for p in f.posts]
    for body in (first, follow):
        assert body['model'] == model and body.get('reasoning_effort') == 'high'
        assert tool_names(body) == {'manage_workspace', 'read_file'} and outside not in json.dumps(body)
    assert selected not in json.dumps(first) and selected not in result.stdout + result.stderr
    assert follow['messages'][:-2] == first['messages']
    assert receipt(follow['messages'], ident, 'read_file', args) == f'2: {selected}'
    if get:
        sessions = [p['headers']['x-opencode-session'] for p in f.posts]
        assert sessions[0] and sessions[0] == sessions[1]
        assert 'x-opencode-session' not in f.requests[0]['headers']


def protocol_defaults(f, sink):
    for model, path, reply in (
        ('muse-spark-trial', '/v1/responses', resp(REPLY)),
        ('gemini-sample', '/v1/models/gemini-sample:streamGenerateContent?alt=sse', gem(REPLY)),
    ):
        configure(f, sink, 'opencode-go', model)
        f.catalog = {'data': [{'id': model, 'protocol': 'chat'}]}
        result = invoke(f, sink, ['ask', '--porcelain', '--no-session', '--no-search', '--tools', 'none',
                                  '-p', NAME, PROMPT], [reply])
        assert result.returncode == 0 and result.stdout.strip() == REPLY, result
        assert not sink.requests and [r['path'] for r in f.requests] == ['/v1/models', path]
        assert [r['method'] for r in f.requests] == ['GET', 'POST']
        for request in f.requests:
            assert request['headers']['authorization'] == 'Bearer ' + TOKEN
            assert request['headers']['x-opencode-client'] == 'term-llm'
        post, = f.posts
        body = post['body']
        assert PROMPT in json.dumps(body) and TOKEN not in json.dumps(body)
        if model.startswith('gemini-'):
            assert post['headers']['x-goog-api-key'] == TOKEN and 'contents' in body and 'model' not in body
        else:
            assert body['model'] == model and 'input' in body and body['stream'] is True


def missing_named_model(f, sink, model):
    configure(f, sink, 'opencode-go', model, allowed=[])
    config = f.config.read_text(encoding='utf-8').replace(f'    model: {model}\n', '', 1)
    f.config.write_text(config, encoding='utf-8')
    result = invoke(f, sink, ['ask', '--no-session', '--no-search', '--porcelain', PROMPT])
    assert result.returncode != 0 and 'model is required' in result.stderr, result
    assert not f.requests and not sink.requests, 'missing profile model inherited another default'
    f.catalog = {'data': [{'id': model}]}
    ask(f, sink, 'explicit model without a profile default', model, [GET, POST], turns=[answer(REPLY)])


def zen_alias(f, sink):
    for allowed in (['big_pickle'], ['big-pickle']):
        configure(f, sink, 'zen', 'big_pickle', allowed=allowed)
        ask(f, sink, 'both Zen IDs must be allowed', 'big_pickle', [], error='allowed_models')
    configure(f, sink, 'zen', 'big_pickle', allowed=['big_pickle', 'big-pickle'])
    body, = ask(f, sink, 'explicit normalized alias', 'big_pickle', [POST], turns=[answer(REPLY)])
    assert body['model'] == 'big-pickle'


def main(binary):
    for family, model in (('zen', 'deepseek-v4-flash'), ('opencode-go', 'deepseek-v4-pro')):
        with Catalog().listen() as sink, OC(binary) as f:
            isolated(f, sink, binary)
            read_with_effort(f, sink, family, model)
            if family == 'opencode-go':
                protocol_defaults(f, sink)
                missing_named_model(f, sink, model)
            else:
                zen_alias(f, sink)
    print('PASS: named default selection, metadata, authorized read replay, effort and protocol defaults')


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    main(Path(sys.argv[1]))
